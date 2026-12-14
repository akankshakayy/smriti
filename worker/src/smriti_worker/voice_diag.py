"""Why voice matching cannot tell people apart, and what fixes it (plan 10.59).

On premises; **numbers only** leave this module (no names, ids, titles, text, audio or
embeddings). Every section is logged as `VOICE DIAG <section> {...}`.

1. PRINTS: every enrolled voiceprint against every other (current = what matching used
   until 10.59, enrollment = the anchor without anything learned), the mean vector's
   length (a large shared direction squeezes every score together), how far learning
   (10.38) moved each print, the two devices of people who recorded twice, the model
   and dimension of every print, and whether any enrollment audio is still stored
   (needed to recompute prints with another model without people re-recording).
2. TRUTH: the labelled speech: answer-key versions (labelling mode, their labelled
   stretches, only time with one person on the track) where they exist, else the
   speaker editor's confirmed names and "Not enrolled" marks (clean lines). Time is cut
   into BLOCK_MS blocks: odd blocks give TRIAL_SECONDS trials, even blocks give up to
   ROOM_SECONDS of in-room speech per enrolled person and meeting.
3. VARIANTS: for each model (the production one and the stronger candidates of 10.46,
   pinned by sha256 in `voice_eval.CANDIDATES`), voiceprints (current / enrollment /
   enrollment mixed with in-room speech / in-room speech only, the in-room part from
   every meeting or only from OTHER meetings), scoring (raw cosine; centred on the
   public cohort's mean; AS-norm against the public cohort plus the not-enrolled voices
   of other meetings, in memory for this run only) and preprocessing (none, WPE
   dereverberation): same-person and different-person score spreads, the top score of
   not-enrolled trials, top-1 accuracy, equal error rate, and the threshold and margin
   with the most names at a wrong-name rate of at most VOICE_TARGET_WRONG_RATE: fitted
   on all trials, and cross-fitted (fit on half the trials, counted on the other half)
   for an honest coverage. Also for the target meeting's trials alone.
4. MODELS: licence, file size, load time and CPU speed (real-time factor).
5. NEW VERSION: the best combination whose voiceprints do not come from the target
   meeting itself (ranked by cross-fitted coverage at the wrong-name target, then by
   equal error rate) matches the target meeting's newest speaker version again, as
   ANOTHER speaker version (the same turns; nothing overwritten, no names written).
"""

from __future__ import annotations

import gc
import json
import logging
import resource
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation, TrackSource
from smriti_backend.settings import Settings
from smriti_backend.speaker_id import crypto, learning
from smriti_backend.speaker_id.decision import Rules
from smriti_backend.speaker_id.models import (
    VoiceEnrollment,
    VoiceProfile,
    VoiceProfileVersion,
)
from smriti_backend.speaker_versions.models import SpeakerVersion
from smriti_backend.storage import Storage
from smriti_worker.asr import SAMPLE_RATE

logger = logging.getLogger(__name__)

STAGE = "voice_diag"
BLOCK_MS = 5 * 60 * 1000
TRIAL_SECONDS = 20.0
ROOM_SECONDS = 60.0
ROOM_SHARE = 0.5  # in-room speech's share when mixed with the enrollment
MIN_TRIAL_SECONDS = 8.0
PCTS = (0, 5, 25, 50, 75, 95, 100)
MODELS = (
    "wespeaker_en_voxceleb_CAM++_LM",
    "3dspeaker_speech_campplus_sv_en_voxceleb_16k",
    "3dspeaker_speech_eres2netv2_sv_zh-cn_16k-common",
    "wespeaker_en_voxceleb_resnet152_LM",
    "wespeaker_en_voxceleb_resnet221_LM",
)
RAW_THRESHOLDS = [round(x, 2) for x in np.arange(-0.3, 1.0, 0.01)]
RAW_MARGINS = (0.0, 0.01, 0.02, 0.03, 0.05, 0.075, 0.1, 0.15, 0.2)
NORM_THRESHOLDS = [round(x, 2) for x in np.arange(-2.0, 12.0, 0.1)]
NORM_MARGINS = (0.0, 0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0)
MIN_TARGET_TRIALS = 10  # fewer enrolled trials in the target meeting: rank on all
SUITE = "voice_diagnosis"

Scored = list[tuple[str, dict[uuid.UUID, float]]]


def _log(section: str, data: dict[str, Any]) -> None:
    logger.info(
        "VOICE DIAG %s %s",
        section,
        json.dumps(data, sort_keys=True, default=str, separators=(",", ":")),
    )


def spread(values: Sequence[float]) -> dict[str, Any]:
    if not len(values):
        return {"n": 0}
    p = np.percentile(np.asarray(values, dtype=np.float64), PCTS)
    return {"n": len(values), **{f"p{q}": round(float(v), 3) for q, v in zip(PCTS, p, strict=True)}}


def unit(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.where(n == 0, 1, n)


def off_diagonal(vectors: Sequence[np.ndarray]) -> list[float]:
    if len(vectors) < 2:
        return []
    m = np.stack(vectors)
    sims = m @ m.T
    return [float(sims[i, j]) for i in range(len(m)) for j in range(i + 1, len(m))]


# --- 1. the voiceprints ---------------------------------------------------------------------


def prints_report(
    db: Session,
    storage: Storage,
    settings: Settings,
    org: uuid.UUID,
    public_mean: np.ndarray | None,
) -> tuple[dict[str, Any], dict[uuid.UUID, np.ndarray], dict[uuid.UUID, np.ndarray]]:
    """The section's numbers, and the current and enrollment-only prints (production
    model) by user."""
    rows = db.scalars(
        select(VoiceProfile)
        .join(User, User.id == VoiceProfile.user_id)
        .where(User.organization_id == org, User.is_active.is_(True))
    ).all()
    model = f"sherpa-onnx:{settings.diarization_embedding_model.stem}"
    models = Counter(f"{'production' if p.model == model else 'other'}/{p.dimension}" for p in rows)
    current: dict[uuid.UUID, np.ndarray] = {}
    anchor: dict[uuid.UUID, np.ndarray] = {}
    moved, shares, learned = [], [], 0
    if crypto.enabled(settings):
        for p in rows:
            if p.model != model:
                continue
            cur = unit(
                np.asarray(crypto.decrypt_vector(p.embedding_encrypted, p.user_id, settings))
            )
            blob = p.anchor_encrypted or p.embedding_encrypted
            anc = unit(np.asarray(crypto.decrypt_vector(blob, p.user_id, settings)))
            current[p.user_id], anchor[p.user_id] = cur, anc
            moved.append(float(cur @ anc))
            if (p.learned_weight or 0) > 0:
                learned += 1
                shares.append(
                    learning.learned_share(p.learned_weight, p.learned_max_weight, settings)
                )
    versions = db.scalars(
        select(VoiceProfileVersion)
        .where(VoiceProfileVersion.user_id.in_([p.user_id for p in rows]))
        .order_by(VoiceProfileVersion.user_id, VoiceProfileVersion.version)
    ).all()
    kinds = Counter(v.change for v in versions)
    # Two devices: the first enrolled version (one recording) against the enrollment
    # after the second recording was averaged in.
    two_devices = []
    first: dict[uuid.UUID, VoiceProfileVersion] = {}
    for v in versions:
        if v.change in ("enrolled", "re_recorded"):
            first[v.user_id] = v
    for p in rows:
        v = first.get(p.user_id)
        if (
            v is None
            or (p.recordings or 1) < 2
            or p.user_id not in anchor
            or not crypto.enabled(settings)
        ):
            continue
        one = unit(
            np.asarray(
                crypto.decrypt_vector(
                    v.anchor_encrypted or v.embedding_encrypted, p.user_id, settings
                )
            )
        )
        two_devices.append(float(one @ anchor[p.user_id]))
    enrollments = db.scalars(
        select(VoiceEnrollment)
        .join(User, User.id == VoiceEnrollment.user_id)
        .where(User.organization_id == org)
    ).all()
    kept = sum(1 for e in enrollments if e.storage_key and storage.exists(e.storage_key))
    used = [
        float((e.quality_metrics or {}).get("used_seconds") or 0)
        for e in enrollments
        if e.quality == "accepted"
    ]
    out: dict[str, Any] = {
        "people": len(rows),
        "models": dict(models),
        "current_pairs": spread(off_diagonal(list(current.values()))),
        "current_pairs_above_0_5": sum(1 for x in off_diagonal(list(current.values())) if x > 0.5),
        "current_pairs_above_0_8": sum(1 for x in off_diagonal(list(current.values())) if x > 0.8),
        "enrollment_pairs": spread(off_diagonal(list(anchor.values()))),
        "enrollment_pairs_above_0_5": sum(
            1 for x in off_diagonal(list(anchor.values())) if x > 0.5
        ),
        "mean_length_current": _mean_length(current),
        "mean_length_enrollment": _mean_length(anchor),
        "learned_people": learned,
        "learned_share": spread(shares),
        "current_vs_enrollment": spread(moved),
        "versions": dict(kinds),
        "two_devices_vs_enrollment": spread(two_devices),
        "enrollments": len(enrollments),
        "enrollment_audio_kept": kept,
        "enrollment_used_seconds": spread(used),
    }
    if public_mean is not None and anchor:
        centred = [unit(v - public_mean) for v in anchor.values()]
        out["enrollment_pairs_centred"] = spread(off_diagonal(centred))
    return out, current, anchor


def _mean_length(prints: dict[uuid.UUID, np.ndarray]) -> float | None:
    if not prints:
        return None
    return round(float(np.linalg.norm(np.mean(np.stack(list(prints.values())), axis=0))), 3)


# --- 2. the labelled speech -------------------------------------------------------------------


@dataclass
class Bit:
    meeting: int
    person: str  # u:<user> (enrolled) or n:... (not enrolled)
    pcm: np.ndarray


@dataclass
class Truth:
    meetings: list[Any]  # voice_eval.Meeting
    source: dict[int, str]  # meeting index -> answer_key | speaker_editor
    trials: list[Bit]  # odd blocks, TRIAL_SECONDS each
    room: list[Bit]  # even blocks, enrolled people, up to ROOM_SECONDS per meeting
    others: list[Bit]  # not-enrolled people, any block (cohort for OTHER meetings)


def load_truth(
    sessions: sessionmaker[Session], storage: Storage, settings: Settings, org: uuid.UUID
) -> Truth:
    from smriti_backend.answer_key.models import AnswerKeyVersion
    from smriti_backend.speaker_id.answer_key import meeting_key
    from smriti_worker import key_eval
    from smriti_worker.speakers import SpeakerAudio
    from smriti_worker.voice_eval import Line, Meeting, load_meetings

    # One meeting's audio in memory at a time (the 11-Dec outage): loaded just before its
    # bits are cut and let go right after.
    meetings = load_meetings(sessions, storage, settings, org, with_audio=False)
    source = {m.index: "speaker_editor" for m in meetings}
    by_cid = {m.conversation_id: m for m in meetings}
    with sessions() as db:
        keyed = list(
            db.scalars(
                select(AnswerKeyVersion.conversation_id)
                .join(Conversation, Conversation.id == AnswerKeyVersion.conversation_id)
                .where(Conversation.organization_id == org)
                .distinct()
            )
        )
        voiced = key_eval._voiced(db)
    for cid in keyed:
        with sessions() as db:
            ak = key_eval._load(db, cid, None)
            if ak is None or not ak.labelled:
                continue
            spans = key_eval.exclusive_spans(key_eval.key_spans(ak.lines, ak.labelled, voiced))
            if not spans:
                continue
            m = by_cid.get(cid)
            if m is None:
                m = Meeting(
                    index=len(meetings),
                    conversation_id=cid,
                    key=meeting_key(db, cid),  # type: ignore[arg-type]
                    lines=[],
                    audio={},
                    provider=None,
                    rules=None,  # type: ignore[arg-type]
                )
                meetings.append(m)
            m.lines = [
                Line(
                    uuid.uuid4(),
                    sp.start_ms,
                    sp.end_ms,
                    TrackSource(sp.source),
                    None,
                    sp.person,
                    True,
                )
                for sp in spans
            ]
            source[m.index] = "answer_key"
    trials, room, others = [], [], []
    for m in meetings:
        if not any(line.person and line.clean for line in m.lines):
            continue
        with sessions() as db:
            audio = SpeakerAudio(db, storage, m.conversation_id)
            tracks = {src: audio.pcm(src) for src in audio.tracks}
        m.audio = {k: v for k, v in tracks.items() if v is not None}
        del audio, tracks
        by: dict[tuple[str, int], list[Any]] = defaultdict(list)
        for line in m.lines:
            if line.person and line.clean:
                for piece in cut_at_blocks(line):
                    by[(line.person, (piece.start_ms // BLOCK_MS) % 2)].append(piece)
        for (person, parity), lines in by.items():
            pcm = m.pcm(lines)
            if pcm is None:
                continue
            # Copies, so neither the joined speech nor the whole tracks stay referenced.
            if person.startswith("n:"):
                others.append(Bit(m.index, person, _own(pcm[: int(30 * SAMPLE_RATE)])))
            if parity == 1:
                size = int(TRIAL_SECONDS * SAMPLE_RATE)
                for i in range(0, len(pcm), size):
                    piece = pcm[i : i + size]
                    if len(piece) >= MIN_TRIAL_SECONDS * SAMPLE_RATE and key_eval.quality_ok(
                        piece, settings
                    ):
                        trials.append(Bit(m.index, person, _own(piece)))
            elif person.startswith("u:"):
                room.append(Bit(m.index, person, _own(pcm[: int(ROOM_SECONDS * SAMPLE_RATE)])))
        # Only the labelled bits are needed from here on: let the meeting's audio go.
        m.audio = {}
        gc.collect()
    return Truth(meetings, source, trials, room, others)


def _own(pcm: np.ndarray) -> np.ndarray:
    return np.array(pcm, dtype=np.float32, copy=True)


def cut_at_blocks(line: Any) -> list[Any]:  # noqa: ANN401 - voice_eval.Line
    """The line cut at BLOCK_MS edges, so each piece lies in one block."""
    from dataclasses import replace

    out, start = [], line.start_ms
    while start < line.end_ms:
        end = min(line.end_ms, (start // BLOCK_MS + 1) * BLOCK_MS)
        out.append(replace(line, start_ms=start, end_ms=end))
        start = end
    return out


def truth_report(truth: Truth, target: int | None) -> dict[str, Any]:
    def count(bits: list[Bit], where: Callable[[Bit], bool]) -> dict[str, Any]:
        sel = [b for b in bits if where(b)]
        return {
            "bits": len(sel),
            "enrolled_people": len({b.person for b in sel if b.person.startswith("u:")}),
            "not_enrolled_people": len(
                {(b.meeting, b.person) for b in sel if b.person.startswith("n:")}
            ),
            "seconds": round(sum(len(b.pcm) for b in sel) / SAMPLE_RATE, 1),
        }

    return {
        "meetings": len(truth.meetings),
        "sources": dict(Counter(truth.source.values())),
        "target_found": target is not None,
        "target_source": truth.source.get(target) if target is not None else None,
        "trials_all": count(truth.trials, lambda b: True),
        "trials_target": count(truth.trials, lambda b: b.meeting == target),
        "room_all": count(truth.room, lambda b: True),
        "room_other_meetings": count(truth.room, lambda b: b.meeting != target),
    }


# --- 3. scoring -------------------------------------------------------------------------------


def _user(person: str) -> uuid.UUID | None:
    return uuid.UUID(person[2:]) if person.startswith("u:") else None


class Variant:
    """One way of scoring: voiceprints per trial meeting, and a scoring."""

    def __init__(
        self,
        name: str,
        prints_for: Callable[[int | None], dict[uuid.UUID, np.ndarray]],
        scoring: str,
        public: np.ndarray | None,
        extra_for: Callable[[int | None], np.ndarray | None],
        top_k: int,
        uses_target: bool,
    ) -> None:
        self.name, self.scoring, self.uses_target = name, scoring, uses_target
        self._prints_for, self._public, self._extra_for, self._k = (
            prints_for,
            public,
            extra_for,
            top_k,
        )
        self._cache: dict[int | None, Callable[[np.ndarray | None], dict[uuid.UUID, float]]] = {}

    @property
    def normalized(self) -> bool:
        return self.scoring == "asnorm"

    def scorer(self, meeting: int | None) -> Callable[[np.ndarray | None], dict[uuid.UUID, float]]:
        if meeting in self._cache:
            return self._cache[meeting]
        from smriti_worker.voice_eval import Scorer

        prints = self._prints_for(meeting)
        mean = (
            np.mean(self._public, axis=0)
            if self.scoring == "centred" and self._public is not None and len(self._public)
            else None
        )
        if mean is not None:
            prints = {u: unit(v - mean) for u, v in prints.items()}
        cohort = None
        if self.scoring == "asnorm":
            parts = [
                p for p in (self._public, self._extra_for(meeting)) if p is not None and len(p)
            ]
            cohort = np.vstack(parts) if parts else None
        scorer = Scorer(prints, cohort, self._k)

        def score(v: np.ndarray | None) -> dict[uuid.UUID, float]:
            if v is None:
                return {}
            v = unit(np.asarray(v, dtype=np.float64))
            if mean is not None:
                v = unit(v - mean)
            return scorer.scores(v, lambda _u: True)

        self._cache[meeting] = score
        return score

    def scored(
        self, trials: Sequence[tuple[int, str, np.ndarray | None]]
    ) -> list[tuple[int, str, dict]]:
        return [(m, person, self.scorer(m)(v)) for m, person, v in trials]


def _rates(scored: Scored, threshold: float, margin: float) -> tuple[int, int, int, int]:
    from smriti_worker.voice_eval import trial_rates

    return trial_rates(scored, threshold, margin)


def measure(scored: Scored, normalized: bool, target_rate: float) -> dict[str, Any]:
    from smriti_worker.voice_eval import calibrate, equal_error_rate

    same, diff, impostor, gaps = [], [], [], []
    top1 = enrolled = 0
    for person, sc in scored:
        if not sc:
            continue
        ranked = sorted(sc.items(), key=lambda kv: -kv[1])
        truth = _user(person)
        if truth is None:
            impostor.append(ranked[0][1])
            continue
        if truth not in sc:
            continue
        enrolled += 1
        same.append(sc[truth])
        diff.extend(s for u, s in sc.items() if u != truth)
        if ranked[0][0] == truth:
            top1 += 1
            if len(ranked) > 1:
                gaps.append(ranked[0][1] - ranked[1][1])
    thresholds = NORM_THRESHOLDS if normalized else RAW_THRESHOLDS
    margins = NORM_MARGINS if normalized else RAW_MARGINS
    fit = calibrate(scored, thresholds, margins, target_rate)
    # Cross-fitted: the bars fitted on one half of the trials, counted on the other.
    named = wrong = correct = total = 0
    for a, b in ((scored[::2], scored[1::2]), (scored[1::2], scored[::2])):
        bars = calibrate(a, thresholds, margins, target_rate)
        n, w, c, e = _rates(b, bars["threshold"], bars["margin"]) if bars else (0, 0, 0, 0)
        if not bars:
            e = sum(1 for p, _ in b if p.startswith("u:"))
        named, wrong, correct, total = named + n, wrong + w, correct + c, total + e
    out: dict[str, Any] = {
        "trials": len(scored),
        "enrolled_trials": enrolled,
        "not_enrolled_trials": len(impostor),
        "same_person": spread(same),
        "different_person": spread(diff),
        "not_enrolled_top": spread(impostor),
        "gap_when_right": spread(gaps),
        "top1": round(top1 / enrolled, 4) if enrolled else None,
        "eer": equal_error_rate(scored),
        "fit": fit,
        "crossfit": {
            "named": named,
            "wrong": wrong,
            "correct": correct,
            "wrong_rate": round(wrong / named, 4) if named else 0.0,
            "coverage": round(correct / total, 4) if total else 0.0,
        },
    }
    if not normalized:
        n, w, c, e = _rates(scored, 0.65, 0.1)
        out["at_0_65_0_1"] = {"named": n, "wrong": w, "coverage": round(c / e, 4) if e else 0.0}
    return out


# --- 4. models ----------------------------------------------------------------------------------


@dataclass
class ModelRun:
    name: str
    embedder: Any  # voice_eval.Embedder
    production: bool
    load_seconds: float
    size_mb: float
    licence: str


def load_model(name: str, settings: Settings) -> ModelRun:
    from smriti_worker.voice_eval import CANDIDATES, Embedder, model_path

    started = time.perf_counter()
    path = model_path(name, settings)
    e = Embedder(path, settings.voice_eval_threads)
    production = name == settings.diarization_embedding_model.stem
    licence = CANDIDATES.get(name, ("", "CC-BY-4.0 (VoxCeleb weights; WeSpeaker code Apache-2.0)"))[
        1
    ]
    return ModelRun(
        name, e, production, round(time.perf_counter() - started, 1),
        round(path.stat().st_size / 1e6, 1), licence,
    )  # fmt: skip


def embed_bits(
    run: ModelRun, bits: Sequence[Bit], pre: str
) -> list[tuple[int, str, np.ndarray | None]]:
    from smriti_worker.dereverb import dereverberate

    out = []
    for b in bits:
        pcm = dereverberate(b.pcm) if pre == "wpe" else b.pcm
        out.append((b.meeting, b.person, run.embedder.embed(pcm)))
    return out


def _mean_by_user(
    vectors: Sequence[tuple[int, str, np.ndarray | None]], skip: int | None
) -> dict[uuid.UUID, np.ndarray]:
    acc: dict[uuid.UUID, list[np.ndarray]] = defaultdict(list)
    for m, person, v in vectors:
        if v is not None and m != skip and (u := _user(person)) is not None:
            acc[u].append(v)
    return {u: unit(np.mean(np.stack(vs), axis=0)) for u, vs in acc.items()}


def variants_for(
    run: ModelRun,
    pre: str,
    room: Sequence[tuple[int, str, np.ndarray | None]],
    others: Sequence[tuple[int, str, np.ndarray | None]],
    public: np.ndarray | None,
    current: dict[uuid.UUID, np.ndarray],
    anchor: dict[uuid.UUID, np.ndarray],
    settings: Settings,
) -> list[Variant]:
    def extra_for(meeting: int | None) -> np.ndarray | None:
        vs = [v for m, _p, v in others if v is not None and m != meeting]
        return np.stack(vs) if vs else None

    def mixed(skip_target: bool) -> Callable[[int | None], dict[uuid.UUID, np.ndarray]]:
        def prints(meeting: int | None) -> dict[uuid.UUID, np.ndarray]:
            # In-room speech from every meeting but the trial's own odd blocks (even
            # blocks are other time), or (skip_target) only from OTHER meetings.
            got = _mean_by_user(room, meeting if skip_target else None)
            out = dict(anchor)
            for u, r in got.items():
                if u in out:
                    out[u] = unit((1 - ROOM_SHARE) * out[u] + ROOM_SHARE * r)
            return out

        return prints

    def room_only(skip_target: bool) -> Callable[[int | None], dict[uuid.UUID, np.ndarray]]:
        return lambda meeting: _mean_by_user(room, meeting if skip_target else None)

    sets: list[tuple[str, Callable[[int | None], dict[uuid.UUID, np.ndarray]], bool]] = []
    if run.production:
        sets += [
            ("current", lambda _m: current, False),
            ("enrollment", lambda _m: anchor, False),
            ("enrollment+room", mixed(False), True),
            ("enrollment+room_other", mixed(True), False),
        ]
    sets += [("room", room_only(False), True), ("room_other", room_only(True), False)]
    out = []
    for prints_name, prints, uses_target in sets:
        for scoring in ("raw", "centred", "asnorm"):
            out.append(
                Variant(
                    f"{run.name}|{prints_name}|{scoring}|{pre}",
                    prints,
                    scoring,
                    public,
                    extra_for,
                    settings.speaker_match_norm_top_k,
                    uses_target,
                )
            )
    return out


# --- 5. the new speaker version ---------------------------------------------------------------


def find_target(db: Session, org: uuid.UUID, title: str) -> uuid.UUID | None:
    from smriti_backend.ops.voice_check import find_meeting

    found = find_meeting(db, org, title)
    return found[0] if len(found) == 1 else None


def already_done(db: Session, conversation_id: uuid.UUID) -> bool:
    return any(
        (v.summary or {}).get("method")
        for v in db.scalars(
            select(SpeakerVersion).where(
                SpeakerVersion.conversation_id == conversation_id,
                SpeakerVersion.status.in_(("matching", "ready")),
            )
        )
    )


def choose(results: list[dict[str, Any]], has_target_trials: bool) -> dict[str, Any] | None:
    """The best variant usable for the new version (voiceprints not from the target
    meeting): most cross-fitted coverage at the wrong-name target, then lowest EER."""
    usable = [r for r in results if not r["uses_target"]]
    key = "target" if has_target_trials else "all"

    def rank(r: dict[str, Any]) -> tuple[float, float]:
        m = r[key]
        ok = m["crossfit"]["wrong_rate"] <= r["target_rate"]
        return (
            m["crossfit"]["coverage"] if ok else -1.0,
            -(m["eer"] if m["eer"] is not None else 1.0),
        )

    with_fit = [r for r in usable if r["all"]["fit"] is not None]
    return max(with_fit, key=rank) if with_fit else None


def make_version(
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    target: uuid.UUID,
    target_index: int | None,
    variant: Variant,
    run: ModelRun,
    pre: str,
    fit: dict[str, Any],
    chosen: dict[str, Any],
) -> dict[str, Any] | None:
    from smriti_worker.dereverb import dereverberate
    from smriti_worker.speaker_version import Method
    from smriti_worker.speaker_version import run as match

    with sessions.begin() as db:
        base = db.scalars(
            select(SpeakerVersion)
            .where(
                SpeakerVersion.conversation_id == target,
                SpeakerVersion.status == "ready",
                SpeakerVersion.turns_key.is_not(None),
            )
            .order_by(SpeakerVersion.created_at)
        ).first()
        if base is None:
            return None
        method_info = {
            "name": variant.name,
            "threshold": fit["threshold"],
            "margin": fit["margin"],
            "chosen_by": {k: chosen[k] for k in ("target_rate",) if k in chosen}
            | {"crossfit_all": chosen["all"]["crossfit"], "eer_all": chosen["all"]["eer"]},
        }
        version = SpeakerVersion(
            conversation_id=target,
            model=base.model,
            status="matching",
            target_speakers=base.target_speakers,
            turns_key=base.turns_key,
            speakers=[],
            summary={
                k: v
                for k, v in (base.summary or {}).items()
                if k in ("separation", "voices_found", "turns")
            }
            | {"based_on": str(base.id), "method": method_info},
        )
        db.add(version)
        db.flush()
        record(
            db,
            actor_id=None,
            action=AuditAction.CREATE,
            resource_type="speaker_version",
            resource_id=version.id,
            details={
                "conversation_id": str(target),
                "method": variant.name,
                "based_on": str(base.id),
            },
        )
        version_id = version.id
    margin = float(fit["margin"])
    threshold = float(fit["threshold"])
    rules = Rules(
        threshold=threshold,
        margin=margin,
        min_speech=settings.speaker_match_min_speech,
        piece_min_score=threshold - (1.0 if variant.normalized else 0.15),
        consistency=settings.speaker_match_consistency,
    )

    class _Extractor:
        model_name = run.name

        @staticmethod
        def embed(pcm: np.ndarray | None) -> np.ndarray | None:
            if pcm is None:
                return None
            return run.embedder.embed(dereverberate(pcm) if pre == "wpe" else pcm)

    method = Method(
        name=variant.name,
        # Voiceprints and cohort never from the target meeting itself.
        voiceprints=variant._prints_for(target_index),
        score=variant.scorer(target_index),
        rules=rules,
        sure_lead=1.0 if variant.normalized else 0.1,
    )
    try:
        return match(version_id, sessions, storage, settings, _Extractor(), method=method)
    except Exception as exc:
        from smriti_backend.speaker_versions.service import fail

        with sessions.begin() as db:
            fail(db, version_id, type(exc).__name__)
        raise


# --- the run ----------------------------------------------------------------------------------


def memory_mb() -> dict[str, float]:
    """This process's resident memory now and at its peak (numbers only)."""
    now = 0.0
    try:
        with open("/proc/self/statm") as f:
            now = int(f.read().split()[1]) * resource.getpagesize() / 1e6
    except (OSError, ValueError, IndexError):
        pass
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e3  # KB on Linux
    return {"rss_mb": round(now, 1), "peak_mb": round(peak, 1)}


def _pres(name: str, production: str) -> tuple[str, ...]:
    return ("none", "wpe") if name in (production, MODELS[0]) else ("none",)


def _variants(
    run_: ModelRun,
    pre: str,
    truth: Truth,
    public: np.ndarray | None,
    current: dict[uuid.UUID, np.ndarray],
    anchor: dict[uuid.UUID, np.ndarray],
    settings: Settings,
) -> list[Variant]:
    room = embed_bits(run_, truth.room, pre)
    others = embed_bits(run_, truth.others, pre)
    return variants_for(run_, pre, room, others, public, current, anchor, settings)


def run(
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    title: str,
    models: Sequence[str] = MODELS,
) -> dict[str, Any]:
    """Measure every combination, then make the new version with the best one.

    Memory (the 11-Dec outage, 10.59): only ONE model is loaded at a time. Each model is
    released before the next is loaded and only its numbers are kept; the chosen model is
    loaded once more at the end to make the version. The meetings' audio is let go once
    the labelled bits are cut (`load_truth`)."""
    from smriti_backend.orgs.config import operator
    from smriti_worker.voice_eval import public_cohort

    started = time.perf_counter()
    run_at = datetime.now(UTC).isoformat()
    with sessions() as db:
        org = operator(db).id
        target = find_target(db, org, title)
    production_name = settings.diarization_embedding_model.stem
    production = load_model(production_name, settings)
    public_prod = public_cohort(settings, production.embedder)
    del production
    gc.collect()
    public_mean = np.mean(public_prod, axis=0) if len(public_prod) > 1 else None
    with sessions() as db:
        prints, current, anchor = prints_report(db, storage, settings, org, public_mean)
    prints["public_cohort"] = len(public_prod)
    prints["public_cohort_pairs"] = (
        spread(off_diagonal(list(public_prod))) if len(public_prod) > 1 else {"n": 0}
    )
    _log("PRINTS", prints)

    truth = load_truth(sessions, storage, settings, org)
    target_index = next((m.index for m in truth.meetings if m.conversation_id == target), None)
    truth_numbers = truth_report(truth, target_index)
    _log("TRUTH", truth_numbers | {"memory": memory_mb()})

    target_rate = settings.voice_target_wrong_rate
    results: list[dict[str, Any]] = []
    speeds = []
    for name in dict.fromkeys((production_name, *models)):
        try:
            run_ = load_model(name, settings)
            public = public_prod if run_.production else public_cohort(settings, run_.embedder)
        except Exception as exc:  # noqa: BLE001 - one model failing does not stop the rest
            _log("MODEL FAILED", {"model": name, "error": type(exc).__name__})
            gc.collect()
            continue
        speed: dict[str, Any] = {}
        for pre in _pres(name, production_name):
            run_.embedder.seconds_in = run_.embedder.seconds_spent = 0.0
            trials = embed_bits(run_, truth.trials, pre)
            if pre == "none":
                speed = {
                    "model": name,
                    "licence": run_.licence,
                    "size_mb": run_.size_mb,
                    "load_seconds": run_.load_seconds,
                    "threads": settings.voice_eval_threads,
                    "audio_seconds": round(run_.embedder.seconds_in, 1),
                    "rtf": round(run_.embedder.seconds_spent / run_.embedder.seconds_in, 4)
                    if run_.embedder.seconds_in
                    else None,
                }
            for variant in _variants(run_, pre, truth, public, current, anchor, settings):
                scored = variant.scored(trials)
                all_ = [(p, s) for _m, p, s in scored]
                tgt = [(p, s) for m, p, s in scored if m == target_index]
                row = {
                    "variant": variant.name,
                    "uses_target": variant.uses_target,
                    "target_rate": target_rate,
                    "candidates": len(variant._prints_for(None)),
                    "all": measure(all_, variant.normalized, target_rate),
                    "target": measure(tgt, variant.normalized, target_rate),
                }
                results.append(row)
                _log("VARIANT", row)
            del trials
        speed |= memory_mb()
        speeds.append(speed)
        _log("MODEL", speed)
        # Nothing of this model outlives its turn: the next one loads into freed memory.
        del run_, public
        gc.collect()

    summary: dict[str, Any] = {"variants": len(results)}
    has_target = (
        target_index is not None
        and sum(1 for b in truth.trials if b.meeting == target_index and b.person.startswith("u:"))
        >= MIN_TARGET_TRIALS
    )
    best = choose(results, has_target)
    summary["ranked_on"] = "target" if has_target else "all"
    if best is not None:
        summary["chosen"] = {
            "variant": best["variant"],
            "fit": best["all"]["fit"],
            "crossfit": best["all"]["crossfit"],
            "eer": best["all"]["eer"],
        }
    top = sorted(
        results,
        key=lambda r: (
            -(
                r["all"]["crossfit"]["coverage"]
                if r["all"]["crossfit"]["wrong_rate"] <= target_rate
                else -1
            ),
            r["all"]["eer"] if r["all"]["eer"] is not None else 1.0,
        ),
    )[:10]
    summary["best_overall"] = [
        {
            "variant": r["variant"],
            "uses_target": r["uses_target"],
            "eer": r["all"]["eer"],
            "crossfit": r["all"]["crossfit"],
        }  # fmt: skip
        for r in top
    ]
    _log("SUMMARY", summary)

    new_version: dict[str, Any] = {"status": "no target meeting"}
    if target is not None and best is not None:
        with sessions() as db:
            done = already_done(db, target)
        if done:
            new_version = {"status": "already made"}
        else:
            new_version = _make_best(
                sessions, storage, settings, target, target_index, truth, best, public_prod,
                current, anchor,
            )  # fmt: skip
    elif target is not None:
        new_version = {"status": "no usable variant (no labelled enrolled speech)"}
    _log("NEW VERSION", new_version)
    seconds = round(time.perf_counter() - started, 1)
    _log("DONE", {"seconds": seconds} | memory_mb())
    store(
        sessions,
        run_at=run_at,
        truth=truth_numbers,
        results=results,
        speeds=speeds,
        summary=summary,
        new_version=new_version,
        seconds=seconds,
    )
    return summary


def _make_best(
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    target: uuid.UUID,
    target_index: int | None,
    truth: Truth,
    best: dict[str, Any],
    public_prod: np.ndarray,
    current: dict[uuid.UUID, np.ndarray],
    anchor: dict[uuid.UUID, np.ndarray],
) -> dict[str, Any]:
    """Load the chosen model again (the only one in memory) and make the version."""
    from smriti_worker.voice_eval import public_cohort

    name, pre = best["variant"].split("|")[0], best["variant"].split("|")[-1]
    run_ = load_model(name, settings)
    public = public_prod if run_.production else public_cohort(settings, run_.embedder)
    variant = next(
        v
        for v in _variants(run_, pre, truth, public, current, anchor, settings)
        if v.name == best["variant"]
    )
    result = make_version(
        sessions, storage, settings, target, target_index, variant, run_, pre,
        best["all"]["fit"], best,
    )  # fmt: skip
    gaps = []
    with sessions() as db:
        v = db.scalars(
            select(SpeakerVersion)
            .where(SpeakerVersion.conversation_id == target)
            .order_by(SpeakerVersion.created_at.desc())
        ).first()
        for s in v.speakers if v else []:
            if s.get("best_score") is not None and s.get("second_score") is not None:
                gaps.append(s["best_score"] - s["second_score"])
    return {
        "status": "ready" if result else "no base version",
        "matching": (result or {}).get("matching"),
        "gap_best_second": spread(gaps),
    }


def store(
    sessions: sessionmaker[Session],
    *,
    run_at: str,
    truth: dict[str, Any],
    results: list[dict[str, Any]],
    speeds: list[dict[str, Any]],
    summary: dict[str, Any],
    new_version: dict[str, Any],
    seconds: float,
) -> None:
    """The run's numbers as an `eval_runs` row (suite voice_diagnosis): numbers only, so
    the result survives the server log's 2,000 lines."""
    from smriti_backend.metrics.evals import import_result

    totals: dict[str, float] = {"seconds": seconds, "variants": float(len(results))}

    def put(prefix: str, data: object) -> None:
        if isinstance(data, bool):
            return
        if isinstance(data, int | float):
            totals[prefix] = float(data)
        elif isinstance(data, dict):
            for k, v in data.items():
                put(f"{prefix}.{k}", v)

    put("truth", truth)
    for s in speeds:
        put(f"model.{s.get('model')}", {k: v for k, v in s.items() if k != "model"})
    chosen = summary.get("chosen") or {}
    put("chosen", {k: v for k, v in chosen.items() if k != "variant"})
    totals["chosen.made_version"] = float(new_version.get("status") == "ready")
    for r in results:
        for part in ("all", "target"):
            m = r[part]
            put(
                f"variant.{r['variant']}.{part}",
                {"eer": m["eer"], "top1": m["top1"], "crossfit": m["crossfit"]},
            )
    data = {
        "suite": SUITE,
        "run_at": run_at,
        "config": {"model": chosen.get("variant") or "none chosen"},
        "sample_count": int(truth.get("meetings") or 0),
        "totals": totals,
        "samples": [],
    }
    try:
        with sessions.begin() as db:
            import_result(db, data, source_file=None)
    except Exception:  # noqa: BLE001 - the log lines hold every number anyway
        logger.exception("voice diag: storing the eval run failed")


def handle(
    payload: dict[str, Any], sessions: sessionmaker[Session], storage: Storage, settings: Settings
) -> None:
    run(sessions, storage, settings, str(payload["title"]), tuple(payload.get("models") or MODELS))

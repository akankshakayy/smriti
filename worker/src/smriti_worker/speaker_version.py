"""Open-set voice matching for a new speaker version (plan 10.58).

Every voice another diarizer found is compared with EVERY enrolled person of the
meeting's organization (the open-set bar, `SPEAKER_MATCH_THRESHOLD_NO_ATTENDEES`), with
exactly the production decision (`speaker_id.decision`): clean speech only (no time
overlapping another voice on the same track, no faint stretches), the whole speech and
its sub-segments must agree, a name only when it clears the threshold and the margin;
otherwise "could be A or B" or unknown. Never forced.

It writes only the `speaker_versions` row (user ids and numbers, a few clip times per
voice): the meeting's current speakers, names and suggestions are untouched. Progress is
logged as `SPEAKER VERSION …` (numbers only)."""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.auth.models import User
from smriti_backend.conversations.models import Conversation, TrackSource
from smriti_backend.settings import Settings
from smriti_backend.speaker_id import crypto
from smriti_backend.speaker_id.decision import (
    Decision,
    Outcome,
    Reason,
    Rules,
    Speech,
    decide,
    too_little,
)
from smriti_backend.speaker_id.matching import ORGANIZATION, print_column, rules_for
from smriti_backend.speaker_id.models import VoiceProfile
from smriti_backend.speaker_versions.models import SpeakerVersion
from smriti_backend.storage import Storage
from smriti_worker.loudness import level_dbfs
from smriti_worker.speakers import SAMPLE_RATE, SpeakerAudio, _scores

logger = logging.getLogger(__name__)

MIN_PIECE_MS = 1500  # shorter clean bits are not used for matching
CLIPS = 3
CLIP_MS = 5000
SURE_LEAD = 0.1  # above the threshold by this much (and a wide margin): "sure"


def _log(tag: str, data: dict[str, Any]) -> None:
    logger.info("SPEAKER VERSION %s %s", tag, json.dumps(data, sort_keys=True, default=str))


@dataclass(frozen=True)
class Piece:
    id: uuid.UUID
    source: TrackSource
    start_ms: int
    end_ms: int


def union(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for s, e in sorted(spans):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def subtract(spans: list[tuple[int, int]], holes: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out = []
    holes = union(holes)
    for s, e in union(spans):
        cur = s
        for hs, he in holes:
            if he <= cur or hs >= e:
                continue
            if hs > cur:
                out.append((cur, hs))
            cur = max(cur, he)
        if cur < e:
            out.append((cur, e))
    return out


def voices_of(turns: list[dict[str, Any]]) -> dict[str, dict[str, list[tuple[int, int]]]]:
    """{label: {source: [spans]}}."""
    out: dict[str, dict[str, list[tuple[int, int]]]] = defaultdict(lambda: defaultdict(list))
    for t in turns:
        out[t["label"]][t["source"]].append((int(t["start_ms"]), int(t["end_ms"])))
    return out


# (speech, clean pieces, the whole speech's embedding, [(seconds, piece embedding)])
Embedded = tuple[Speech, list[Piece], Any, list[tuple[float, Any]]]


def clean_speech(
    voices: dict[str, dict[str, list[tuple[int, int]]]],
    label: str,
    audio: SpeakerAudio | None,
    min_dbfs: float,
) -> tuple[Speech, list[Piece]]:
    """The voice's time on its own (no other voice on the track at once), loud enough,
    in pieces of at least MIN_PIECE_MS."""
    speech = Speech()
    clean: list[Piece] = []
    for source, spans in voices[label].items():
        mine = union(spans)
        speech.total_seconds += sum(e - s for s, e in mine) / 1000
        others = [sp for lb, by in voices.items() if lb != label for sp in by.get(source, [])]
        alone = subtract(mine, others)
        speech.overlap_seconds += (
            sum(e - s for s, e in mine) - sum(e - s for s, e in alone)
        ) / 1000
        # No audio (10.60, planning for the host): nothing is judged faint here.
        pcm = audio.pcm(TrackSource(source)) if audio is not None else None
        for s, e in alone:
            if e - s < MIN_PIECE_MS:
                continue
            if pcm is not None:
                part = pcm[s * SAMPLE_RATE // 1000 : e * SAMPLE_RATE // 1000]
                if len(part) and level_dbfs(part) < min_dbfs:
                    speech.faint_seconds += (e - s) / 1000
                    continue
            clean.append(Piece(uuid.uuid4(), TrackSource(source), s, e))
    speech.clean = clean
    return speech, clean


def clips_of(pieces: list[Piece], spans: dict[str, list[tuple[int, int]]]) -> list[dict[str, Any]]:
    """Up to CLIPS short clips spread over the meeting: the longest clean piece in each
    third of the voice's time (its plain turns when there is no clean speech)."""
    pool = [(p.source.value, p.start_ms, p.end_ms) for p in pieces] or [
        (src, s, e) for src, sp in spans.items() for s, e in sp if e - s >= 1000
    ]
    if not pool:
        return []
    pool.sort(key=lambda x: x[1])
    lo, hi = pool[0][1], pool[-1][2]
    width = max(1, (hi - lo) / CLIPS)
    chosen = []
    for i in range(CLIPS):
        part = [x for x in pool if lo + i * width <= x[1] < lo + (i + 1) * width]
        if part:
            chosen.append(max(part, key=lambda x: x[2] - x[1]))
    if len(chosen) < CLIPS:
        for x in sorted(pool, key=lambda x: x[1] - x[2]):
            if x not in chosen:
                chosen.append(x)
            if len(chosen) == CLIPS:
                break
    out = []
    for src, s, e in sorted(chosen, key=lambda x: x[1]):
        mid = (s + e) // 2
        start = max(s, mid - CLIP_MS // 2)
        out.append({"source": src, "start_ms": start, "end_ms": min(e, start + CLIP_MS)})
    return out


@dataclass(frozen=True)
class Method:
    """How a speaker version scores voices (10.59): the voiceprints, a score function
    (an embedding -> {user: score}), the bars on that scale, and how far above the
    threshold a name counts as sure."""

    name: str
    voiceprints: dict[uuid.UUID, Any]
    score: Callable[[Any], dict[uuid.UUID, float]]
    rules: Rules
    sure_lead: float


def sureness(d: Decision, sure_lead: float = SURE_LEAD) -> str:
    if d.outcome == Outcome.SUGGESTED:
        lead = (d.best_score or 0) - (d.threshold or 0)
        gap = (d.best_score or 0) - (d.second_score if d.second_score is not None else -1e9)
        return "sure" if lead >= sure_lead and gap >= 2 * (d.margin or 0) else "likely"
    if d.reason == Reason.AMBIGUOUS:
        return "could_be_a_or_b"
    return "unknown"


def enrolled(db: Session, org: uuid.UUID, model: str, settings: Settings) -> dict:
    rows = db.execute(
        select(VoiceProfile.user_id, print_column(settings))
        .join(User, User.id == VoiceProfile.user_id)
        .where(User.organization_id == org, User.is_active.is_(True), VoiceProfile.model == model)
    ).all()
    if not crypto.enabled(settings):
        return {}
    return {u: crypto.decrypt_vector(b, u, settings) for u, b in rows}


def run(
    version_id: uuid.UUID,
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    extractor: Any,  # noqa: ANN401 - VoiceprintExtractor (embed, model_name)
    *,
    method: Method | None = None,
    embedded: Callable[[str, dict], Embedded] | None = None,
) -> dict[str, Any] | None:
    """`method` (10.59): another way of scoring (its voiceprints, score function, bars
    and what counts as sure); by default the production one. `embedded` (10.60): each
    voice's speech and embeddings made elsewhere (the R730 host), so no audio or model
    is loaded here; given a label and the voices, it returns them."""
    started = time.perf_counter()
    with sessions() as db:
        version = db.get(SpeakerVersion, version_id)
        if version is None or version.turns_key is None:
            return None
        conversation = db.get(Conversation, version.conversation_id)
        assert conversation is not None
        with storage.open(version.turns_key) as f:
            turns = json.loads(f.read())["turns"]
        voices = voices_of(turns)
        if method is None:
            voiceprints = enrolled(db, conversation.organization_id, extractor.model_name, settings)
            rules = rules_for(db, conversation.id, ORGANIZATION, settings)
        else:
            voiceprints, rules = method.voiceprints, method.rules
        audio = SpeakerAudio(db, storage, conversation.id) if embedded is None else None
        created = version.created_at
    _log(
        "MATCHING",
        {
            "voices": len(voices),
            "enrolled": len(voiceprints),
            "threshold": rules.threshold,
            "margin": rules.margin,
        },
    )

    def score(v: Any) -> dict:  # noqa: ANN401
        return method.score(v) if method is not None else _scores(v, voiceprints)

    lead = method.sure_lead if method is not None else SURE_LEAD
    speakers = []
    for label in sorted(voices, key=lambda x: int(x.split()[-1])):
        if embedded is not None:
            speech, clean, whole_v, piece_vs = embedded(label, voices)
        else:
            assert audio is not None
            speech, clean = clean_speech(voices, label, audio, settings.low_audio_dbfs)
        if not voiceprints or too_little(speech, rules) is not None:
            d = decide(voiceprints and {u: 0.0 for u in voiceprints}, [], speech, rules)
        elif embedded is not None:
            d = decide(score(whole_v), [(sec, score(v)) for sec, v in piece_vs], speech, rules)
        else:
            pcm, _ = audio.speech(clean, settings.speaker_match_max_seconds)
            whole = score(extractor.embed(pcm) if pcm is not None else None)
            pieces = [
                (sec, score(extractor.embed(p)))
                for p, sec in audio.pieces(
                    clean, settings.speaker_match_piece_seconds, settings.speaker_match_max_pieces
                )
            ]
            d = decide(whole, pieces, speech, rules)
        named = d.outcome == Outcome.SUGGESTED
        speakers.append(
            {
                "label": label,
                "seconds": round(speech.total_seconds, 1),
                "clean_seconds": round(speech.clean_seconds, 1),
                "outcome": d.outcome.value,
                "sureness": sureness(d, lead),
                "reason": d.reason.value if d.reason else None,
                "user_id": str(d.best_user) if named and d.best_user else None,
                "best_user": str(d.best_user) if d.best_user else None,
                "best_score": d.best_score,
                "second_user": str(d.second_user) if d.second_user else None,
                "second_score": d.second_score,
                "threshold": d.threshold,
                "margin": d.margin,
                "consistency": d.consistency,
                "clips": clips_of(clean, voices[label]),
            }
        )
        _log(
            "VOICE",
            {
                k: speakers[-1][k]
                for k in ("label", "seconds", "sureness", "reason", "best_score", "second_score")
            },
        )
    counts = {
        "speakers": len(speakers),
        "named": sum(1 for s in speakers if s["outcome"] == "suggested"),
        "sure": sum(1 for s in speakers if s["sureness"] == "sure"),
        "likely": sum(1 for s in speakers if s["sureness"] == "likely"),
        "could_be_a_or_b": sum(1 for s in speakers if s["sureness"] == "could_be_a_or_b"),
        "unknown": sum(1 for s in speakers if s["sureness"] == "unknown"),
        "enrolled_people": len(voiceprints),
        "threshold": rules.threshold,
        "margin": rules.margin,
        "voice_model": extractor.model_name if extractor is not None else None,
        "method": method.name if method is not None else "production",
        "matching_seconds": round(time.perf_counter() - started, 1),
    }
    with sessions.begin() as db:
        version = db.get(SpeakerVersion, version_id, with_for_update=True)
        if version is None:
            return None
        now = datetime.now(UTC)
        version.speakers = speakers
        version.summary = {
            **(version.summary or {}),
            "matching": counts,
            "total_seconds": round((now - created).total_seconds(), 1),
        }
        version.status = "ready"
        version.finished_at = now
        result = dict(version.summary)
    _log("READY", result)
    return result

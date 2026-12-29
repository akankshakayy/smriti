"""Scoring and learning from a meeting's answer key (plans 10.56, 10.57). On premises;
numbers only leave this module (no names, text, audio or embeddings).

Only the key's fully labelled stretches count. A key line is a person (a Smriti user:
enrolled when they have a voiceprint), a guest (this meeting only, never enrolled),
overlap (two or more at once) or unsure; overlap, unsure and unlabelled lines are left
out of scoring and reported in seconds.

- `separation`: the meeting's diarized speakers (as production made them) against the
  key: missed / false speech and speaker confusion inside the labelled stretches,
  speaker-count error, speakers holding two people, people split, short turns, per
  person (`diar_score`).
- `matching`: voice matching on the diarized speakers, as `identify_speakers` decides,
  against every enrolled person (open set): correct names, WRONG names (to another
  enrolled person, or to a guest / someone not enrolled), "could be A or B", unknown.
- `learn`: confirmed key speech teaches enrolled people's voiceprints. Only clean,
  single-speaker speech (no other key line on the track at the same time, no overlap or
  unsure, the voiceprint quality checks for loudness and clipping). The labelled time
  is cut into BLOCK_MS blocks: even blocks teach, odd blocks are held out. The update
  is kept only if held-out wrong names (trials of every labelled person, guests too)
  do not rise; otherwise it is tried person by person, and what still raises them is
  not applied. Applied updates are voiceprint versions (rollback on /voice). Guests and
  people without a voiceprint never get one.
"""

from __future__ import annotations

import json
import logging
import math
import types
import uuid
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.answer_key.checks import queue_check
from smriti_backend.jobs import JobQueue
from smriti_backend.jobs.progress import report
from smriti_backend.settings import Settings
from smriti_backend.storage import Storage
from smriti_worker.diar_score import RefLine, Turn, interval_union, score

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
BLOCK_MS = 5 * 60 * 1000
TRIAL_SECONDS = 10.0
MIN_SPAN_MS = 1500
SCORED_KINDS = ("person", "guest")


def _log(section: str, data: dict[str, Any]) -> None:
    logger.info(
        "KEY EVAL %s %s",
        section,
        json.dumps(data, sort_keys=True, default=str, separators=(",", ":")),
    )


@dataclass(frozen=True)
class Span:
    source: str
    start_ms: int
    end_ms: int
    kind: str
    person: str | None  # u:<user> (enrolled), n:p<user> (no voiceprint), n:g<guest>


def clip(spans: Sequence[tuple[int, int]], start: int, end: int) -> list[tuple[int, int]]:
    return [(max(s, start), min(e, end)) for s, e in spans if min(e, end) > max(s, start)]


def subtract(a: Sequence[tuple[int, int]], b: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """Time in `a` that is not in `b`."""
    out: list[tuple[int, int]] = []
    holes = interval_union(b)
    for s, e in interval_union(a):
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


def person_of(speaker: dict[str, Any], voiced: set[uuid.UUID]) -> str | None:
    kind = speaker.get("kind")
    if kind == "person" and speaker.get("user_id"):
        u = uuid.UUID(str(speaker["user_id"]))
        return f"u:{u}" if u in voiced else f"n:p{u}"
    if kind == "guest" and speaker.get("guest"):
        return f"n:g{int(speaker['guest'])}"
    return None


def key_spans(
    lines: Sequence[dict[str, Any]], labelled: Sequence[Sequence[int]], voiced: set[uuid.UUID]
) -> list[Span]:
    """The key's lines inside the labelled stretches (cut at their edges)."""
    out = []
    for x in lines:
        speaker = x.get("speaker") or {}
        for s, e in clip(
            [(int(a), int(b)) for a, b in labelled], int(x["start_ms"]), int(x["end_ms"])
        ):
            out.append(
                Span(x["source"], s, e, speaker.get("kind", "none"), person_of(speaker, voiced))
            )
    return out


def reference(
    spans: Sequence[Span], labelled: Sequence[Sequence[int]], turns: Sequence[Turn]
) -> tuple[list[RefLine], list[Turn], dict[str, float]]:
    """Reference lines (persons and guests), the diarizer's turns inside the scored
    time (labelled, minus overlap / unsure / unlabelled lines), and what was left out."""
    left_out = defaultdict(list)
    for sp in spans:
        if sp.kind not in SCORED_KINDS or sp.person is None:
            left_out[sp.source].append((sp.start_ms, sp.end_ms))
    ref = [
        RefLine(sp.source, sp.start_ms, sp.end_ms, sp.person, None)
        for sp in spans
        if sp.kind in SCORED_KINDS and sp.person is not None
    ]
    ranges = [(int(a), int(b)) for a, b in labelled]
    kept: list[Turn] = []
    for t in turns:
        for s, e in subtract(clip(ranges, t.start_ms, t.end_ms), left_out.get(t.source, [])):
            kept.append(Turn(t.source, s, e, t.speaker))
    seconds = Counter()
    for sp in spans:
        seconds[sp.kind] += (sp.end_ms - sp.start_ms) / 1000
    return (
        ref,
        kept,
        {
            "labelled_seconds": round(sum(b - a for a, b in ranges) / 1000, 1),
            "overlap_seconds": round(seconds["overlap"], 1),
            "unsure_seconds": round(seconds["unsure"], 1),
            "unlabelled_seconds": round(seconds["none"], 1),
        },
    )


def _load(db: Session, conversation_id: uuid.UUID, number: int | None) -> Any:  # noqa: ANN401
    from smriti_backend.answer_key.models import AnswerKeyVersion

    stmt = select(AnswerKeyVersion).where(AnswerKeyVersion.conversation_id == conversation_id)
    if number is not None:
        stmt = stmt.where(AnswerKeyVersion.number == number)
    return db.scalars(stmt.order_by(AnswerKeyVersion.number.desc()).limit(1)).first()


def _voiced(db: Session) -> set[uuid.UUID]:
    from smriti_backend.speaker_id.models import VoiceProfile

    return set(db.scalars(select(VoiceProfile.user_id)))


def _current_segments(db: Session, conversation_id: uuid.UUID) -> tuple[Any, list[Any]]:
    from smriti_backend.conversations.models import Transcript, TranscriptSegment
    from smriti_backend.conversations.versions import current_transcript_ids

    base = db.scalars(
        select(Transcript).where(
            Transcript.conversation_id == conversation_id,
            Transcript.id.in_(current_transcript_ids()),
        )
    ).first()
    if base is None:
        return None, []
    return base, list(
        db.scalars(select(TranscriptSegment).where(TranscriptSegment.transcript_id == base.id))
    )


def _store(
    sessions: sessionmaker[Session],
    cid: uuid.UUID,
    number: int,
    kind: str,
    result: dict[str, Any],
    requested_by: str | None,
) -> None:
    from smriti_backend.answer_key.models import AnswerKeyScore

    with sessions.begin() as db:
        db.add(
            AnswerKeyScore(
                conversation_id=cid,
                key_number=number,
                kind=kind,
                result=result,
                requested_by=uuid.UUID(requested_by) if requested_by else None,
            )
        )


def separation(
    sessions: sessionmaker[Session],
    conversation_id: uuid.UUID,
    number: int | None,
    requested_by: str | None = None,
) -> dict[str, Any] | None:
    with sessions() as db:
        key = _load(db, conversation_id, number)
        if key is None or not key.labelled:
            return None
        spans = key_spans(key.lines, key.labelled, _voiced(db))
        _, segments = _current_segments(db, conversation_id)
        turns = [
            Turn(s.source.value, s.start_ms, s.end_ms, s.speaker_label)
            for s in segments
            if s.source is not None and s.speaker_label
        ]
        number = key.number
    ref, hyp, left = reference(spans, key.labelled, turns)
    result = {"key_number": number, **left, **score(ref, hyp)}
    result["missed_speech"] = result.pop("missed")
    result["false_speech_seconds"] = result.pop("outside_lines_seconds")
    _log("SEPARATION", result)
    _store(sessions, conversation_id, number, "separation", result, requested_by)
    return result


def segment_people(segments: Sequence[Any], spans: Sequence[Span]) -> dict[uuid.UUID, str]:
    """{line id: the key person holding at least half of it}, persons and guests only."""
    by_source: dict[str, list[Span]] = defaultdict(list)
    for sp in spans:
        if sp.kind in SCORED_KINDS and sp.person:
            by_source[sp.source].append(sp)
    out: dict[uuid.UUID, str] = {}
    for s in segments:
        if s.source is None:
            continue
        length = s.end_ms - s.start_ms
        shares: Counter[str] = Counter()
        for sp in by_source.get(s.source.value, ()):
            ms = min(s.end_ms, sp.end_ms) - max(s.start_ms, sp.start_ms)
            if ms > 0 and sp.person:
                shares[sp.person] += ms
        if shares and length > 0:
            person, ms = shares.most_common(1)[0]
            if ms >= 0.5 * length:
                out[s.id] = person
    return out


def matching(
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    conversation_id: uuid.UUID,
    number: int | None,
    requested_by: str | None = None,
) -> dict[str, Any] | None:
    from smriti_backend.speaker_id.answer_key import MeetingKey
    from smriti_backend.speaker_id.matching import ORGANIZATION, rules_for
    from smriti_worker.speakers import SpeakerAudio, clean_speech_by_label
    from smriti_worker.voice_eval import (
        Embedder,
        Line,
        Meeting,
        Scorer,
        Setting,
        clusters_of,
        embed_clusters,
        enrolled_prints,
        judge,
        tally,
    )

    with sessions() as db:
        key = _load(db, conversation_id, number)
        if key is None or not key.labelled:
            return None
        number = key.number
        spans = key_spans(key.lines, key.labelled, _voiced(db))
        base, segments = _current_segments(db, conversation_id)
        if base is None:
            return None
        people = segment_people(segments, spans)
        diarized = {s.id: s.speaker_label for s in segments}
        audio = SpeakerAudio(db, storage, conversation_id)
        speech = clean_speech_by_label(db, segments, diarized, audio, settings)
        clean = {line.id for sp in speech.values() for line in sp.clean}
        tracks = {src: audio.pcm(src) for src in audio.tracks}
        rules = rules_for(db, conversation_id, ORGANIZATION, settings)
        from smriti_backend.conversations.models import Conversation

        org = db.get(Conversation, conversation_id).organization_id  # type: ignore[union-attr]
    m = Meeting(
        index=0,
        conversation_id=conversation_id,
        key=MeetingKey(conversation_id, base.id, [], {}),
        lines=[
            Line(
                s.id,
                s.start_ms,
                s.end_ms,
                s.source,
                s.speaker_label,
                people.get(s.id),
                s.id in clean,
            )
            for s in segments
        ],
        audio={k: v for k, v in tracks.items() if v is not None},
        provider=base.provider,
        rules=rules,
    )
    e = Embedder(settings.diarization_embedding_model, settings.voice_eval_threads)
    prints = enrolled_prints(
        sessions, settings, org, f"sherpa-onnx:{settings.diarization_embedding_model.stem}"
    )
    clusters = clusters_of(m)
    embed_clusters(m, clusters, e, settings)
    prod = Setting(
        threshold=rules.threshold,
        margin=settings.speaker_match_margin,
        piece_min=settings.speaker_match_piece_min_score,
        consistency=settings.speaker_match_consistency,
        min_speech=settings.speaker_match_min_speech,
    )
    outcomes = [judge(c, Scorer(prints, None, 0), prod, rules) for c in clusters]
    result = {
        "key_number": number,
        **tally(outcomes, clusters),
        "wrong_names_to_guests": sum(
            1
            for o, c in zip(outcomes, clusters, strict=True)
            if o == "wrong_not_enrolled" and c.truth and c.truth.startswith("n:g")
        ),
        "enrolled_prints": len(prints),
        "threshold": prod.threshold,
        "margin": prod.margin,
        "speakers_left_out": len({s.speaker_label for s in segments if s.speaker_label})
        - len(clusters),
    }
    _log("MATCHING", result)
    _store(sessions, conversation_id, number, "matching", result, requested_by)
    return result


# --- learning ---------------------------------------------------------------------------


def exclusive_spans(spans: Sequence[Span]) -> list[Span]:
    """Person and guest time with nobody else labelled on the same track at once (and
    no overlap / unsure line there), at least MIN_SPAN_MS long."""
    out = []
    for sp in spans:
        if sp.kind not in SCORED_KINDS or sp.person is None:
            continue
        others = [
            (o.start_ms, o.end_ms)
            for o in spans
            if o.source == sp.source and o is not sp and o.person != sp.person
        ]
        for s, e in subtract([(sp.start_ms, sp.end_ms)], others):
            if e - s >= MIN_SPAN_MS:
                out.append(Span(sp.source, s, e, sp.kind, sp.person))
    return out


def held_out(span: Span) -> bool:
    return (span.start_ms // BLOCK_MS) % 2 == 1


def quality_ok(pcm: np.ndarray, settings: Settings) -> bool:
    if pcm is None or len(pcm) < MIN_SPAN_MS * SAMPLE_RATE // 1000:
        return False
    x = pcm.astype(np.float32) / 32768.0 if pcm.dtype == np.int16 else pcm.astype(np.float32)
    rms = float(np.sqrt(np.mean(x * x))) or 1e-9
    level = 20 * math.log10(rms)
    clipping = float(np.mean(np.abs(x) >= 0.999))
    return level >= settings.voice_quality_min_level_dbfs and clipping <= (
        settings.voice_quality_max_clipping
    )


def rates(scored: Sequence[tuple[str, dict]], threshold: float, margin: float) -> dict[str, Any]:
    from smriti_worker.voice_eval import trial_rates

    named, wrong, correct, enrolled = trial_rates(list(scored), threshold, margin)
    return {
        "trials": len(scored),
        "named": named,
        "wrong": wrong,
        "correct": correct,
        "wrong_rate": round(wrong / named, 4) if named else 0.0,
    }


def not_worse(before: dict[str, Any], after: dict[str, Any]) -> bool:
    return after["wrong"] <= before["wrong"] and after["wrong_rate"] <= before["wrong_rate"]


def candidate_print(
    profile: Any,  # noqa: ANN401
    voice: Sequence[float],
    weight: float,
    settings: Settings,
) -> np.ndarray:
    """The voiceprint `learning.learn` would make, computed without changing anything."""
    from smriti_backend.speaker_id import crypto, learning

    copy = types.SimpleNamespace(
        user_id=profile.user_id,
        embedding_encrypted=profile.embedding_encrypted,
        anchor_encrypted=profile.anchor_encrypted,
        learned_encrypted=profile.learned_encrypted,
        learned_weight=profile.learned_weight or 0.0,
        learned_max_weight=profile.learned_max_weight or 0.0,
        samples=profile.samples,
        recordings=profile.recordings,
        enrolled_seconds=profile.enrolled_seconds,
    )
    learning.learn(copy, voice, weight, settings)  # type: ignore[arg-type]
    v = np.asarray(crypto.decrypt_vector(copy.embedding_encrypted, profile.user_id, settings))
    return v / (np.linalg.norm(v) or 1.0)


def learn(
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    conversation_id: uuid.UUID,
    number: int | None,
    requested_by: str | None = None,
) -> dict[str, Any] | None:
    from smriti_backend.audit.logger import record
    from smriti_backend.audit.models import AuditAction
    from smriti_backend.speaker_id import crypto, learning
    from smriti_backend.speaker_id.matching import ATTENDEES, rules_for
    from smriti_backend.speaker_id.models import VoiceChange, VoiceProfile, VoiceProfileUpdate
    from smriti_worker.speakers import SpeakerAudio
    from smriti_worker.voice_eval import Embedder, Scorer, enrolled_prints

    model = f"sherpa-onnx:{settings.diarization_embedding_model.stem}"
    with sessions() as db:
        key = _load(db, conversation_id, number)
        if key is None or not key.labelled:
            return None
        number = key.number
        label = f"answer key v{number}"
        voiced = _voiced(db)
        spans = exclusive_spans(key_spans(key.lines, key.labelled, voiced))
        audio = SpeakerAudio(db, storage, conversation_id)
        from smriti_backend.conversations.models import Conversation, TrackSource

        org = db.get(Conversation, conversation_id).organization_id  # type: ignore[union-attr]
        # Held out at the lower (attendee) bar: where a wrong name shows first.
        rules = rules_for(db, conversation_id, ATTENDEES, settings)
        done = set(
            db.scalars(
                select(VoiceProfileUpdate.user_id).where(
                    VoiceProfileUpdate.conversation_id == conversation_id,
                    VoiceProfileUpdate.speaker_label == label,
                    VoiceProfileUpdate.model == model,
                )
            )
        )
        pcm_of: dict[Span, np.ndarray] = {}
        for sp in spans:
            track = audio.pcm(TrackSource(sp.source))
            if track is None:
                continue
            part = track[sp.start_ms * SAMPLE_RATE // 1000 : sp.end_ms * SAMPLE_RATE // 1000]
            if quality_ok(part, settings):
                pcm_of[sp] = part
    e = Embedder(settings.diarization_embedding_model, settings.voice_eval_threads)
    prints = enrolled_prints(sessions, settings, org, model)
    teach: dict[uuid.UUID, list[np.ndarray]] = defaultdict(list)
    test: dict[str, list[np.ndarray]] = defaultdict(list)
    for sp, pcm in pcm_of.items():
        if held_out(sp):
            test[sp.person or ""].append(pcm)
        elif sp.person and sp.person.startswith("u:"):
            teach[uuid.UUID(sp.person[2:])].append(pcm)
    trials: list[tuple[str, np.ndarray]] = []
    size = int(TRIAL_SECONDS * SAMPLE_RATE)
    for n, (person, parts) in enumerate(test.items(), 1):
        report(sessions, "learn_from_key", conversation_id, "held_out", n, len(test))
        joined = np.concatenate(parts)
        for i in range(0, len(joined) - size // 2, size):
            v = e.embed(joined[i : i + size])
            if v is not None:
                trials.append((person, v))
    skipped: Counter[str] = Counter()
    candidates: dict[uuid.UUID, tuple[np.ndarray, list[float], float, float]] = {}
    with sessions() as db:
        for n, (user, parts) in enumerate(teach.items(), 1):
            report(sessions, "learn_from_key", conversation_id, "teaching", n, len(teach))
            profile = db.get(VoiceProfile, user)
            if user in done:
                skipped["already_learned"] += 1
                continue
            if profile is None:
                continue
            fresh = profile.model != model  # 10.73: its voiceprint is made here
            joined = np.concatenate(parts)[: int(settings.speaker_match_max_seconds * SAMPLE_RATE)]
            seconds = len(joined) / SAMPLE_RATE
            if seconds < settings.speaker_match_min_speech:
                skipped["not_enough_speech"] += 1
                continue
            v = e.embed(joined)
            if v is None:
                skipped["not_enough_speech"] += 1
                continue
            if not fresh:
                old = crypto.decrypt_vector(profile.embedding_encrypted, user, settings)
                if learning.cosine(old, list(v)) < settings.voice_learn_min_score:
                    skipped["too_different"] += 1
                    continue
            weight = learning.meeting_weight(seconds, settings)
            candidates[user] = (
                np.asarray(v) if fresh else candidate_print(profile, list(v), weight, settings),
                list(v),
                weight,
                seconds,
            )

    def evaluate(changed: dict[uuid.UUID, np.ndarray]) -> dict[str, Any]:
        merged = {**prints, **changed}
        sc = Scorer(merged, None, 0)
        return rates(
            [(p, sc.scores(v, lambda u: True)) for p, v in trials],
            rules.threshold,
            settings.speaker_match_margin,
        )

    before = evaluate({})
    accepted: dict[uuid.UUID, Any] = {}
    after = before
    if candidates and not trials:
        skipped["no_held_out_speech"] += len(candidates)
    elif candidates:
        joint = evaluate({u: c[0] for u, c in candidates.items()})
        if not_worse(before, joint):
            accepted, after = dict(candidates), joint
        else:
            for u, c in candidates.items():
                trial = evaluate({**{x: accepted[x][0] for x in accepted}, u: c[0]})
                if not_worse(before, trial):
                    accepted[u], after = c, trial
                else:
                    skipped["held_out_worse"] += 1
    applied = rebuilt = 0
    with sessions.begin() as db:
        for user, c in candidates.items():
            profile = db.get(VoiceProfile, user, with_for_update=True)
            if profile is None:
                continue
            if user in accepted:
                _, voice, weight, seconds = c
                actor = uuid.UUID(requested_by) if requested_by else None
                if profile.model != model:
                    version = learning.rebuild(db, profile, voice, weight, model, settings, actor)
                    rebuilt += 1
                else:
                    learning.learn(profile, voice, weight, settings)
                    version = learning.record_version(db, profile, VoiceChange.LEARNED, actor)
                applied += 1
                db.add(
                    VoiceProfileUpdate(
                        user_id=user,
                        conversation_id=conversation_id,
                        speaker_label=label,
                        model=model,
                        seconds=round(seconds, 1),
                        applied=True,
                        weight=round(weight, 1),
                        version=version.version,
                        taught_by=uuid.UUID(requested_by) if requested_by else None,
                    )
                )
            else:
                db.add(
                    VoiceProfileUpdate(
                        user_id=user,
                        conversation_id=conversation_id,
                        speaker_label=label,
                        model=model,
                        seconds=round(c[3], 1),
                        applied=False,
                        reason="held_out_worse",
                        taught_by=uuid.UUID(requested_by) if requested_by else None,
                    )
                )
            record(
                db,
                actor_id=uuid.UUID(requested_by) if requested_by else None,
                action=AuditAction.EDIT,
                resource_type="voice_profile",
                resource_id=user,
                details={
                    "learned_from_answer_key": str(conversation_id),
                    "key_number": number,
                    "applied": user in accepted,
                },
            )
    result = {
        "key_number": number,
        "people_considered": len(teach),
        "candidates": len(candidates),
        "applied": applied,
        "rebuilt": rebuilt,
        "voice_model": model,
        "skipped": dict(skipped),
        "held_out_before": before,
        "held_out_after": after,
        "held_out_people": len(test),
        "block_minutes": BLOCK_MS // 60000,
    }
    _log("LEARNING", result)
    _store(sessions, conversation_id, number, "learning", result, requested_by)
    return result


def version_score(
    ref: Sequence[Span], turns: Sequence[dict[str, Any]], speakers: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    """A speaker version's names against the key (10.66), on the key's scored lines only
    (persons and guests). Named speech is right when the key says the same enrolled
    person, wrong otherwise (another person, a person with no voiceprint, or a guest).
    Per voice: the key person holding most of its labelled speech. Numbers only."""
    user_of = {s["label"]: s.get("user_id") for s in speakers}
    sure = {s["label"]: s.get("sureness") for s in speakers}
    by_source: dict[str, list[Span]] = defaultdict(list)
    for sp in ref:
        if sp.kind in SCORED_KINDS and sp.person is not None:
            by_source[sp.source].append(sp)
    enrolled_seconds = sum(
        (sp.end_ms - sp.start_ms) / 1000 for sps in by_source.values() for sp in sps
        if sp.person and sp.person.startswith("u:")
    )  # fmt: skip
    named = wrong = correct = 0.0
    per_voice: dict[str, Counter[str]] = defaultdict(Counter)
    for t in turns:
        for sp in by_source.get(t["source"], []):
            ov = (min(t["end_ms"], sp.end_ms) - max(t["start_ms"], sp.start_ms)) / 1000
            if ov <= 0:
                continue
            per_voice[t["label"]][sp.person or ""] += ov
            user = user_of.get(t["label"])
            if user:
                named += ov
                if sp.person == f"u:{user}":
                    correct += ov
                else:
                    wrong += ov
    voices_named = voices_wrong = sure_wrong = 0
    for label, people in per_voice.items():
        user = user_of.get(label)
        if not user:
            continue
        voices_named += 1
        if people.most_common(1)[0][0] != f"u:{user}":
            voices_wrong += 1
            sure_wrong += sure.get(label) == "sure"
    return {
        "named_seconds": round(named, 1),
        "wrong_seconds": round(wrong, 1),
        "correct_seconds": round(correct, 1),
        "wrong_rate": round(wrong / named, 4) if named else 0.0,
        "enrolled_seconds": round(enrolled_seconds, 1),
        "coverage": round(correct / enrolled_seconds, 4) if enrolled_seconds else 0.0,
        "voices_named": voices_named,
        "voices_wrong": voices_wrong,
        "sure_voices_wrong": sure_wrong,
        "voice_wrong_rate": round(voices_wrong / voices_named, 4) if voices_named else 0.0,
    }


def turns_separation(
    spans: Sequence[Span], labelled: Sequence[Sequence[int]], turns: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    """A speaker version's turns scored as `separation` scores the current speakers."""
    ref, hyp, left = reference(
        spans,
        labelled,
        [Turn(t["source"], int(t["start_ms"]), int(t["end_ms"]), t["label"]) for t in turns],
    )
    result = {**left, **score(ref, hyp)}
    result["missed_speech"] = result.pop("missed")
    result["false_speech_seconds"] = result.pop("outside_lines_seconds")
    return result


def key_blocks(
    spans: Sequence[Span], labelled: Sequence[Sequence[int]]
) -> list[tuple[int, int, list[Span]]]:
    """(start, end, the key's spans there) of each BLOCK_MS block, inside the labelled
    stretches."""
    out = []
    for a, b in labelled:
        for n in range(int(a) // BLOCK_MS, (int(b) - 1) // BLOCK_MS + 1):
            lo, hi = max(int(a), n * BLOCK_MS), min(int(b), (n + 1) * BLOCK_MS)
            cut = [
                Span(s.source, max(s.start_ms, lo), min(s.end_ms, hi), s.kind, s.person)
                for s in spans
                if min(s.end_ms, hi) > max(s.start_ms, lo)
            ]
            if cut:
                out.append((lo, hi, cut))
    return out


def speaker_versions(
    sessions: sessionmaker[Session],
    storage: Storage,
    conversation_id: uuid.UUID,
    number: int | None,
    requested_by: str | None = None,
) -> list[dict[str, Any]]:
    """Each ready speaker version of the meeting (newest 5) scored against the key; one
    `answer_key_scores` row (kind `speaker_version`) each. The joint version's newest
    score is what may make joint naming the production default (≤ 2% wrong)."""
    from smriti_backend.speaker_versions.models import SpeakerVersion

    with sessions() as db:
        key = _load(db, conversation_id, number)
        if key is None or not key.labelled:
            return []
        spans = key_spans(key.lines, key.labelled, _voiced(db))
        number, labelled = key.number, key.labelled
        versions = list(
            db.scalars(
                select(SpeakerVersion)
                .where(
                    SpeakerVersion.conversation_id == conversation_id,
                    SpeakerVersion.status == "ready",
                )
                .order_by(SpeakerVersion.created_at.desc())
                .limit(5)
            )
        )
    out = []
    for i, v in enumerate(versions):
        if v.turns_key is None:
            continue
        with storage.open(v.turns_key) as f:
            turns = json.loads(f.read())["turns"]
        method = ((v.summary or {}).get("method") or {}).get("name") or "production"
        result = {
            "key_number": number,
            "version_id": str(v.id),
            "method": method,
            "model": v.model,
            "base_version": (v.summary or {}).get("base_version"),
            "voice_model": ((v.summary or {}).get("matching") or {}).get("voice_model"),
            **version_score(spans, turns, v.speakers or []),
            # 10.70: the same separation numbers as the current speakers get.
            "separation": turns_separation(spans, labelled, turns),
            # 10.73: per 5-minute block: even ones taught voiceprints, odd ones did not.
            "blocks": [
                {
                    "from_minute": lo // 60000,
                    "separation": turns_separation(cut, [[lo, hi]], turns),
                    **version_score(cut, turns, v.speakers or []),
                }
                for lo, hi, cut in key_blocks(spans, labelled)
            ],
        }
        hidden = ("version_id", "base_version")  # ids stay in the database
        _log(
            "SPEAKER VERSION",
            {"version": i, **{a: b for a, b in result.items() if a not in hidden}},
        )
        _store(sessions, conversation_id, number, "speaker_version", result, requested_by)
        out.append(result)
    return out


def handle_scoring(
    payload: dict[str, Any], sessions: sessionmaker[Session], storage: Storage, settings: Settings
) -> None:
    """Separation (no audio) then voice matching on the key's labelled stretches."""
    cid = uuid.UUID(payload["conversation_id"])
    number, by = payload.get("key_number"), payload.get("requested_by")
    report(sessions, "key_eval", cid, "separation", 1, 4)
    separation(sessions, cid, number, by)
    report(sessions, "key_eval", cid, "speaker_versions", 2, 4)
    speaker_versions(sessions, storage, cid, number, by)  # 10.66, no model needed
    report(sessions, "key_eval", cid, "matching", 3, 4)
    matching(sessions, storage, settings, cid, number, by)
    report(sessions, "key_eval", cid, "audio", 4, 4)
    from smriti_worker.key_audio import audio

    try:
        audio(sessions, storage, settings, cid, number, by)  # 10.72, explains, never blocks
    except Exception as exc:  # noqa: BLE001
        logger.warning("KEY EVAL AUDIO failed: %s", type(exc).__name__)


def handle_learning(
    payload: dict[str, Any],
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    queue: JobQueue,
) -> None:
    cid = uuid.UUID(payload["conversation_id"])
    by = payload.get("requested_by")
    result = learn(sessions, storage, settings, cid, payload.get("key_number"), by)
    if result and result["applied"]:
        # 10.71: before and after, on the labelled blocks and on other meetings.
        with sessions.begin() as db:
            queue_check(db, queue, cid, result["key_number"], by)
            # 10.73: versions named with an older voice model are named again.
            from smriti_backend.speaker_versions.service import rematch_outdated

            rematch_outdated(db, queue, cid, settings.voice_model_name)

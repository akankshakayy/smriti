"""The fixed test set for separating and naming speakers (plan 10.76): every meeting whose
answer key has a fully labelled stretch, separated again with each method and scored the
same way, so a change is compared on exactly the same speech before it is used. It grows
with every block someone labels.

Runs in the app (labels, audio and voiceprints never leave it). Per method, over the
whole set and per meeting: missed / false / confusion, people and speakers found, and
names given by the voiceprints (right and wrong seconds). `held_out` counts odd 5-minute
blocks only: even ones taught voiceprints, so only odd ones are honest about names.

Methods: `current` (as production separates now), `current+even` (each speech stretch
brought to the same loudness first), `voiceprints…` (10.75, `voice_windows`), and the
stored speaker versions (`stored:…`), alone and with voiceprints on top. Only the labelled
stretch (plus a little around it) is separated, so a run takes minutes.

Numbers only: one `SEPARATION TEST SET {…}` log line per method and one eval run (suite
`separation-test-set`)."""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.settings import Settings
from smriti_backend.storage import Storage
from smriti_worker import key_eval as k
from smriti_worker import voice_windows as vw
from smriti_worker.diar_score import interval_union

logger = logging.getLogger(__name__)
SUITE = "separation-test-set"
STAGE = "separation_set"
AROUND_MS = 30_000
MAX_WRONG = 0.20  # the project's targets: under 20% wrongly separated ...
MAX_WRONG_NAMES = 0.02  # ... and at most 2 wrong names in 100

# (name, even loudness first, options). Chosen on simulated rooms (10.75 report), never on
# the labelled meetings, so their score stays honest.
_FAST = vw.Options(window_ms=1500, threshold=0.35, margin=0.05, smooth_ms=3000)
VOICE_METHODS: tuple[tuple[str, bool, vw.Options], ...] = (
    ("voiceprints", False, _FAST),
    ("voiceprints+even", True, _FAST),
    ("voiceprints strict", False, replace(_FAST, threshold=0.45, margin=0.1)),
    ("voiceprints very strict", False, replace(_FAST, threshold=0.55, margin=0.1)),
    ("voiceprints 2.5 s", False, replace(_FAST, window_ms=2500, threshold=0.3)),
    ("voiceprints whole stretch", False, replace(_FAST, smooth_ms=60_000)),
)


def _log(tag: str, data: dict[str, Any]) -> None:
    logger.info("%s %s", tag, json.dumps(data, sort_keys=True, default=str, separators=(",", ":")))


class Remember:
    """The same piece of audio is embedded once, whatever method asks for it."""

    def __init__(self, embed: vw.Embed) -> None:
        self._embed, self._seen = embed, dict[tuple[int, int], Any]()

    def __call__(self, pcm: np.ndarray) -> Sequence[float] | None:
        key = (pcm.__array_interface__["data"][0], len(pcm))
        if key not in self._seen:
            self._seen[key] = self._embed(pcm)
        return self._seen[key]


def names_score(
    spans: Sequence[k.Span], turns: Sequence[dict[str, Any]], people: dict[str, uuid.UUID]
) -> dict[str, float]:
    speakers = [{"label": label, "user_id": str(u)} for label, u in people.items()]
    got = k.version_score(spans, turns, speakers)
    return {x: got[x] for x in ("named_seconds", "correct_seconds", "wrong_seconds",
                                "enrolled_seconds", "voices_named", "voices_wrong")}  # fmt: skip


def measure(
    spans: Sequence[k.Span],
    labelled: Sequence[Sequence[int]],
    turns: Sequence[dict[str, Any]],
    people: dict[str, uuid.UUID],
) -> dict[str, Any]:
    """One method on one meeting: over the labelled stretch and per 5-minute block."""

    def one(cut: Sequence[k.Span], where: Sequence[Sequence[int]]) -> dict[str, Any]:
        s = k.turns_separation(cut, where, turns)
        return {
            "seconds": s["seconds"],
            "wrong": s["error_rate"],
            "missed": s["missed_speech"],
            "false": s["false"],
            "confusion": s["confusion"],
            "people": s["people"],
            "speakers": s["speakers"],
            "holding_two": s["speakers_holding_two_or_more"],
            **names_score(cut, turns, people),
        }

    return {
        **one(spans, labelled),
        "blocks": [
            {"from_minute": lo // 60000, "held_out": (lo // k.BLOCK_MS) % 2 == 1,
             **one(cut, [[lo, hi]])}
            for lo, hi, cut in k.key_blocks(spans, labelled)
        ],
    }  # fmt: skip


def together(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Several meetings (or blocks) as one: rates weighted by their scored seconds."""
    total = sum(r["seconds"] for r in rows)
    out: dict[str, Any] = {"seconds": round(total, 1)}
    for x in ("wrong", "missed", "false", "confusion"):
        out[x] = round(sum((r[x] or 0) * r["seconds"] for r in rows) / total, 4) if total else None
    for x in ("people", "speakers", "holding_two"):
        out[x] = sum(r[x] for r in rows)
    named, wrong = (sum(r[x] for r in rows) for x in ("voices_named", "voices_wrong"))
    enrolled = sum(r["enrolled_seconds"] for r in rows)
    out["voices_named"], out["voices_wrong"] = named, wrong
    for x in ("named_seconds", "wrong_seconds"):  # speech, not names: a mixed voice counts
        out[x] = round(sum(r[x] for r in rows), 1)
    out["wrong_names"] = round(wrong / named, 4) if named else 0.0
    out["right_names"] = (
        round(sum(r["correct_seconds"] for r in rows) / enrolled, 4) if enrolled else None
    )
    return out


def beats(new: dict[str, Any], current: dict[str, Any]) -> bool:
    """A method may replace the current one: less speech wrongly separated on the whole
    set, and no more than 2 wrong names in 100."""
    return new["wrong"] < current["wrong"] and new["wrong_names"] <= MAX_WRONG_NAMES


def unheard(
    spans: Sequence[k.Span], turns: Sequence[dict[str, Any]], speech: Sequence[tuple[int, int]]
) -> float:
    """Missed seconds of the key's lines in which not even evened-out audio holds speech:
    pauses inside a line, which no method can find."""
    missed = k.subtract(
        [(s.start_ms, s.end_ms) for s in spans if s.kind in k.SCORED_KINDS],
        [(t["start_ms"], t["end_ms"]) for t in turns],
    )
    return round(sum(b - a for a, b in k.subtract(missed, speech)) / 1000, 1)


def as_turns(turns: Sequence[Sequence[int]], source: str, shift: int) -> list[dict[str, Any]]:
    return [
        {"source": source, "start_ms": s + shift, "end_ms": e + shift, "label": f"Voice {w + 1}"}
        for s, e, w in turns
    ]


def methods_on(
    pcm: np.ndarray,
    shift: int,
    source: str,
    prints: dict[uuid.UUID, Any],
    eng: Any,  # noqa: ANN401 - `windowed.engines`
    voice: Callable[..., Any],
    stored: dict[str, list[dict[str, Any]]],
) -> tuple[dict[str, tuple[list[dict[str, Any]], dict[str, uuid.UUID]]], list[tuple[int, int]]]:
    """Every method's turns on one stretch of one track (times of the meeting), who the
    voiceprints gave each voice to, and where evened-out audio holds speech."""
    from smriti_worker import windowed
    from smriti_worker.voiceprint import speech_spans

    s: Settings = eng.settings
    separation = Remember(eng.voices.embed)
    voice = Remember(voice)
    ms = k.SAMPLE_RATE // 1000
    heard = [(a // ms, b // ms) for a, b in speech_spans(pcm)]
    even = vw.even_loudness(pcm, heard)
    out: dict[str, tuple[list[dict[str, Any]], dict[str, uuid.UUID]]] = {}
    vad: dict[bool, list[tuple[int, int]]] = {}
    cut: dict[bool, list[tuple[int, int]]] = {}
    for loud, audio, name in ((False, pcm, "current"), (True, even, "current+even")):
        track = windowed.stretches(eng, audio, source, windowed.cut_settings(s), lambda: None)
        out[name] = (
            as_turns(windowed.turns_of(s, track, len(audio), None), source, shift),
            {},
        )
        cut[loud] = sorted((p.start_ms, p.end_ms) for p in track.pieces)
        vad[loud] = [(a // ms, b // ms) for a, b in speech_spans(audio)]
    windows: dict[tuple[bool, int, int, str], list[vw.Window]] = {}

    def with_voiceprints(
        loud: bool, o: vw.Options, pieces: Sequence[tuple[int, int]], base: str
    ) -> tuple[list[dict[str, Any]], dict[str, uuid.UUID]]:
        audio = even if loud else pcm
        speech = interval_union([*vad[loud], *pieces])
        key = (loud, o.window_ms, o.hop_ms, base)
        if key not in windows:
            windows[key] = vw.score_windows(audio, speech, prints, voice, o.window_ms, o.hop_ms)
        cuts = sorted({x for p in pieces for x in p})
        turns, people = vw.separate(audio, speech, windows[key], separation, o, cuts)
        return (
            as_turns(turns, source, shift),
            {f"Voice {n + 1}": u for n, u in people.items()},
        )

    for name, loud, o in VOICE_METHODS:
        out[name] = with_voiceprints(loud, o, cut[loud], "own")
    length = len(pcm) // ms
    for name, turns in stored.items():
        here = [
            (max(0, t["start_ms"] - shift), min(length, t["end_ms"] - shift))
            for t in turns
            if t["source"] == source and t["end_ms"] > shift and t["start_ms"] < shift + length
        ]
        out[f"stored:{name}"] = ([t for t in turns if t["source"] == source], {})
        _, loud, o = VOICE_METHODS[0]
        out[f"stored:{name}+voiceprints"] = with_voiceprints(loud, o, sorted(here), name)
    return out, [(a + shift, b + shift) for a, b in vad[True]]


def keys_of(db: Session, only: Sequence[str] | None = None) -> list[Any]:
    """Each meeting's newest answer key, where it has a fully labelled stretch."""
    from smriti_backend.answer_key.models import AnswerKeyVersion

    newest: dict[uuid.UUID, Any] = {}
    for row in db.scalars(select(AnswerKeyVersion).order_by(AnswerKeyVersion.number)):
        newest[row.conversation_id] = row
    return [
        x
        for c, x in sorted(newest.items(), key=lambda i: str(i[0]))
        if x.labelled and (only is None or str(c) in only)
    ]


def stored_versions(db: Session, storage: Storage, cid: uuid.UUID) -> dict[str, list[dict]]:
    """The newest ready speaker version of each other diarizer (not the joint ones)."""
    from smriti_backend.speaker_versions.models import SpeakerVersion

    out: dict[str, list[dict]] = {}
    for v in db.scalars(
        select(SpeakerVersion)
        .where(SpeakerVersion.conversation_id == cid, SpeakerVersion.status == "ready")
        .order_by(SpeakerVersion.created_at.desc())
    ):
        name = v.model.split("/")[-1]
        if (v.summary or {}).get("method") or v.turns_key is None or name in out:
            continue
        with storage.open(v.turns_key) as f:
            out[name] = json.loads(f.read())["turns"]
    return out


def run(
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    eng: Any = None,  # noqa: ANN401 - `windowed.engines` (tests: a fake)
    extractor: Any = None,  # noqa: ANN401 - the voiceprint model
    only: Sequence[str] | None = None,
) -> dict[str, Any] | None:
    from smriti_backend.conversations.models import Conversation, TrackSource
    from smriti_worker import windowed
    from smriti_worker.speaker_version import enrolled
    from smriti_worker.speakers import SpeakerAudio
    from smriti_worker.voiceprint import VoiceprintExtractor

    started = time.perf_counter()
    eng = eng or windowed.engines(settings)
    extractor = extractor or VoiceprintExtractor(settings)
    rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    meetings = []
    with sessions() as db:
        wanted = [(x.conversation_id, x.number) for x in keys_of(db, only)]
    for cid, number in wanted:
        with sessions() as db:
            key = k._load(db, cid, number)
            meeting = db.get(Conversation, cid)
            assert meeting is not None
            spans = k.key_spans(key.lines, key.labelled, k._voiced(db))
            labelled = [[int(a), int(b)] for a, b in key.labelled]
            prints = enrolled(db, meeting.organization_id, extractor.model_name, settings)
            stored = stored_versions(db, storage, cid)
            reader = SpeakerAudio(db, storage, cid)
        turns: dict[str, list[dict[str, Any]]] = defaultdict(list)
        people: dict[str, dict[str, uuid.UUID]] = defaultdict(dict)
        speech: list[tuple[int, int]] = []
        for source in sorted({s.source for s in spans}):
            pcm = reader.pcm(TrackSource(source))
            if pcm is None:
                continue
            ms = k.SAMPLE_RATE // 1000
            for n, (a, b) in enumerate(
                interval_union([(x - AROUND_MS, y + AROUND_MS) for x, y in labelled])
            ):
                a = max(0, a)
                got, heard = methods_on(
                    pcm[a * ms : b * ms], a, source, prints, eng, extractor.embed, stored
                )
                speech += heard
                for name, (t, who) in got.items():
                    # Voices of separate stretches are only the same when named the same.
                    tag = {x["label"]: f"{source}/{n}/{x['label']}" for x in t}
                    tag |= {label: f"u:{u}" for label, u in who.items()}
                    if name.startswith("stored:") and not who and "+" not in name:
                        tag = {x["label"]: x["label"] for x in t}
                    turns[name] += [{**x, "label": tag[x["label"]]} for x in t]
                    people[name] |= {f"u:{u}": u for u in who.values()}
        meetings.append(
            {
                "meeting": str(cid),
                "key_number": number,
                "enrolled_prints": len(prints),
                "not_even_faint_speech_seconds": unheard(spans, turns["current"], speech),
            }
        )
        for name, t in turns.items():
            result = measure(spans, labelled, t, people[name])
            rows[name].append({"meeting": str(cid), **result})
    if not rows:
        _log("SEPARATION TEST SET", {"meetings": 0})
        return None
    totals = {}
    for name, got in rows.items():
        held = [b for r in got for b in r["blocks"] if b["held_out"]]
        totals[name] = {**together(got), "held_out": together(held) if held else None}
    current = totals["current"]
    for name, t in totals.items():
        _log(
            "SEPARATION TEST SET",
            {
                "method": name,
                "meetings": len(rows[name]),
                **t,
                "beats_current": name != "current" and beats(t, current),
                "meets_targets": t["wrong"] < MAX_WRONG and t["wrong_names"] <= MAX_WRONG_NAMES,
                "blocks": [
                    {x: b[x] for x in ("from_minute", "wrong", "missed", "confusion", "people",
                                       "speakers", "named_seconds", "wrong_seconds")}
                    for r in rows[name] for b in r["blocks"]
                ],
            },
        )  # fmt: skip
    result = {
        "meetings": meetings,
        "methods": totals,
        "seconds": round(time.perf_counter() - started, 1),
        "voice_model": extractor.model_name,
    }
    _log("SEPARATION TEST SET DONE", {x: result[x] for x in ("meetings", "seconds")})
    store(sessions, result, rows)
    return result


def store(
    sessions: sessionmaker[Session], result: dict[str, Any], rows: dict[str, list[dict[str, Any]]]
) -> None:
    from smriti_backend.metrics.models import EvalRun

    count = Counter(m["meeting"] for m in result["meetings"])
    with sessions.begin() as db:
        db.add(
            EvalRun(
                suite=SUITE,
                run_at=datetime.now(UTC),
                provider="on-premises",
                model=result["voice_model"][:200],
                verified_samples=len(count),
                sample_count=len(count),
                totals={
                    f"{name}.{x}": float(v)
                    for name, t in result["methods"].items()
                    for x, v in t.items()
                    if isinstance(v, int | float) and not isinstance(v, bool)
                },
                samples=[{"method": n, **r} for n, got in rows.items() for r in got],
            )
        )


def handle(
    payload: dict[str, Any], sessions: sessionmaker[Session], storage: Storage, settings: Settings
) -> None:
    if settings.live_cluster_model is None:
        _log("SEPARATION TEST SET", {"skipped": "LIVE_CLUSTER_MODEL is not set"})
        return
    run(sessions, storage, settings, only=payload.get("meetings"))

"""Speaker separation measured on a labelled meeting (plan 10.49), and the diarizer
variants that run in the app compared on it (10.50). On premises; numbers only leave
this module (no names, titles, text, audio or embeddings).

Reference: each line of the current version with its speaker as people corrected it
(`speaker_id.labels.effective_labels`); two labels confirmed as the same enrolled person
are one person (`speaker_id.answer_key`). "Me" (the recorder's own mic in an online
meeting, never diarized) is left out. The meeting's own result is each line's diarized
label; every variant is a fresh run of the batch diarizer on the meeting's audio, scored
on the same lines (`diar_score.score`). Missed and false speech are measured against
voice activity detection (Silero, from faster-whisper), since nobody marked speech
in time.

Caveat stated in every result: lines nobody corrected count as right, so the numbers
are a floor on the errors unless the whole meeting was checked.

Run: stage `diar_eval` (`{"title": ...}` or `{"conversation_id": ...}`), queued at
start-up by OPS_DIAR_EVAL_MEETINGS; logged as `DIAR EVAL <section> {...}` and stored
as an `eval_runs` row (suite speaker_separation).
"""

from __future__ import annotations

import io
import json
import logging
import resource
import time
import uuid
import wave
from datetime import UTC, datetime
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.conversations.models import (
    Conversation,
    MeetingType,
    TrackSource,
    TranscriptSegment,
)
from smriti_backend.settings import Settings
from smriti_backend.storage import Storage
from smriti_worker.diar_score import RefLine, Turn, score, speech_vs_lines

logger = logging.getLogger(__name__)

SUITE = "speaker_separation"
SAMPLE_RATE = 16000
MIC_LABEL = "Me"
# Clustering thresholds tried with no count (the deployed one is always included).
THRESHOLDS = (0.6, 0.7, 0.8)
CAVEAT = (
    "reference = lines as corrected; lines nobody corrected count as right, so errors "
    "are a floor unless the whole meeting was checked"
)


def _log(section: str, data: dict[str, Any]) -> None:
    logger.info(
        "DIAR EVAL %s %s",
        section,
        json.dumps(data, sort_keys=True, default=str, separators=(",", ":")),
    )


def reference_lines(db: Session, conversation_id: uuid.UUID) -> tuple[list[RefLine], dict]:
    """The meeting's lines with their corrected (reference) and diarized speakers."""
    from smriti_backend.speaker_id.answer_key import meeting_key
    from smriti_backend.speaker_id.labels import effective_labels

    key = meeting_key(db, conversation_id)
    if key is None:
        return [], {"transcript": False}
    segments = list(
        db.scalars(select(TranscriptSegment).where(TranscriptSegment.transcript_id == key.base_id))
    )
    labels = effective_labels(db, segments)
    out: list[RefLine] = []
    for s in segments:
        ref = labels.get(s.id)
        if not ref or s.speaker_label == MIC_LABEL or ref == MIC_LABEL or s.source is None:
            continue
        person = key.person_of_line.get(s.id) or f"l:{ref}"
        out.append(
            RefLine(
                source=s.source.value,
                start_ms=s.start_ms,
                end_ms=s.end_ms,
                person=person,
                hyp=s.speaker_label,
                moved=ref != s.speaker_label,
            )
        )
    return out, key.counts()


def _wav(pcm: np.ndarray) -> io.BytesIO:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.astype(np.int16).tobytes())
    buf.seek(0)
    return buf


def vad_speech(pcm: np.ndarray) -> list[tuple[int, int]]:
    """Detected speech (ms spans) of one track."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    audio = pcm.astype(np.float32) / 32768.0 if pcm.dtype == np.int16 else pcm
    spans = get_speech_timestamps(audio, VadOptions(min_silence_duration_ms=300, speech_pad_ms=100))
    return [(s["start"] * 1000 // SAMPLE_RATE, s["end"] * 1000 // SAMPLE_RATE) for s in spans]


def sherpa_turns(
    pcm: np.ndarray, settings: Settings, threshold: float, target: int | None
) -> tuple[list[tuple[int, int, str]], float]:
    from smriti_worker.diarization import SherpaOnnxDiarizer

    s = settings.model_copy(
        update={
            "diarization_cluster_threshold": threshold,
            "diarization_num_threads": settings.voice_eval_threads,
        }
    )
    started = time.perf_counter()
    turns = SherpaOnnxDiarizer(s).diarize(_wav(pcm), num_speakers=target)
    return [(t.start_ms, t.end_ms, str(t.speaker)) for t in turns], time.perf_counter() - started


def run(
    sessions: sessionmaker[Session],
    storage: Storage,
    settings: Settings,
    conversation_id: uuid.UUID,
    variants: bool = True,
) -> dict[str, Any]:
    from smriti_backend.speaker_id.attendees import speaker_hint
    from smriti_worker.speakers import SpeakerAudio

    with sessions() as db:
        conversation = db.get(Conversation, conversation_id)
        assert conversation is not None
        lines, key = reference_lines(db, conversation_id)
        online = conversation.meeting_type == MeetingType.ONLINE
        expected = conversation.expected_speakers
        hint = speaker_hint(db, conversation)
        audio = SpeakerAudio(db, storage, conversation_id)
        tracks = {
            src: audio.pcm(src) for src in audio.tracks if not (online and src == TrackSource.MIC)
        }
    tracks = {k: v for k, v in tracks.items() if v is not None}
    audio_hours = sum(len(v) for v in tracks.values()) / SAMPLE_RATE / 3600
    result: dict[str, Any] = {
        "run_at": datetime.now(UTC).isoformat(),
        "caveat": CAVEAT,
        "answer_key": key,
        "expected_speakers": expected,
        "speakers_hint": hint,
        "audio_hours": round(audio_hours, 3),
    }
    stored = score(lines)
    result["stored"] = stored
    _log("STORED", {k: result[k] for k in ("caveat", "answer_key", "expected_speakers",
                                            "speakers_hint", "audio_hours")} | stored)  # fmt: skip
    speech: dict[str, Any] = {}
    for src, pcm in tracks.items():
        spans = [(x.start_ms, x.end_ms) for x in lines if x.source == src.value]
        speech[src.value] = speech_vs_lines(vad_speech(pcm), spans)
    result["speech"] = speech
    _log("SPEECH", speech)
    if not variants:
        return result
    tried: list[tuple[str, float, int | None]] = [
        (f"threshold {settings.diarization_cluster_threshold:.2f}",
         settings.diarization_cluster_threshold, None)
    ]  # fmt: skip
    tried += [(f"threshold {th:.2f}", th, None) for th in THRESHOLDS
              if abs(th - settings.diarization_cluster_threshold) > 1e-6]  # fmt: skip
    target = expected or hint
    if target:
        tried.append(
            (f"threshold {settings.diarization_cluster_threshold:.2f} target {target}",
             settings.diarization_cluster_threshold, target)
        )  # fmt: skip
    out = []
    for name, th, n in tried:
        turns: list[Turn] = []
        seconds = 0.0
        try:
            for src, pcm in tracks.items():
                found, took = sherpa_turns(pcm, settings, th, n)
                seconds += took
                turns += [Turn(src.value, s, e, sp) for s, e, sp in found]
        except Exception as exc:  # noqa: BLE001 - reported, never stops the eval
            row = {"pipeline": "sherpa-onnx", "variant": name, "error": type(exc).__name__}
        else:
            row = {
                "pipeline": "sherpa-onnx",
                "variant": name,
                "cpu_seconds_per_audio_hour": round(seconds / audio_hours, 1)
                if audio_hours
                else None,
                "threads": settings.voice_eval_threads,
                "peak_memory_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
                **score(lines, turns),
            }
        out.append(row)
        _log("VARIANT", row)
    result["variants"] = out
    return result


def _flat(prefix: str, data: object, out: dict[str, float]) -> None:
    if isinstance(data, bool | int | float) and data is not None:
        out[prefix] = float(data)
    elif isinstance(data, dict):
        for k, v in data.items():
            if k not in ("per_person", "per_speaker"):
                _flat(f"{prefix}.{k}" if prefix else str(k), v, out)


def store(sessions: sessionmaker[Session], result: dict[str, Any]) -> None:
    from smriti_backend.metrics.evals import import_result

    totals: dict[str, float] = {}
    _flat("stored", result.get("stored"), totals)
    _flat("speech", result.get("speech"), totals)
    for row in result.get("variants", []):
        _flat(f"variant.{row['variant']}", row, totals)
    data = {
        "suite": SUITE,
        "run_at": result["run_at"],
        "model": "speaker separation",
        "sample_count": 1,
        "totals": totals,
        "samples": [],
    }
    try:
        with sessions.begin() as db:
            import_result(db, data, source_file=None)
    except Exception:  # noqa: BLE001 - the log lines hold every number anyway
        logger.exception("diar eval: storing the eval run failed")


def find(sessions: sessionmaker[Session], payload: dict[str, Any]) -> uuid.UUID | None:
    if payload.get("conversation_id"):
        return uuid.UUID(payload["conversation_id"])
    from smriti_backend.ops.voice_check import find_meeting
    from smriti_backend.orgs.config import operator

    with sessions() as db:
        found = find_meeting(db, operator(db).id, str(payload.get("title", "")))
    if len(found) != 1:
        _log("MEETING", {"matches": len(found)})
        return None
    return found[0]


def handle(payload: dict[str, Any], sessions: sessionmaker[Session], storage: Storage,
           settings: Settings) -> None:  # fmt: skip
    cid = find(sessions, payload)
    if cid is None:
        return
    result = run(sessions, storage, settings, cid, variants=bool(payload.get("variants", True)))
    store(sessions, result)

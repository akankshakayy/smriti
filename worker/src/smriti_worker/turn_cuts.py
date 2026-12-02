"""Speaker-turn cuts (the Indic worker in production, 10.17; first written for the
turn-based evaluation).

Whole-track (today): the recognizer hears the track in ~10-minute pieces and
diarization labels its words afterwards. Turn-based (the STT plan's proposal):
cut the track into speaker turns first and transcribe each turn on its own, so
every word's speaker is known and the model hears one voice at a time.

Cuts: speaker turns in time order; consecutive turns of the same speaker less than
MERGE_GAP_MS apart are merged; each cut is padded by PAD_MS on both sides (so a
word at a boundary is not clipped); a cut longer than MAX_CUT_MS is split at its
quietest moment before that length. Padding can make neighbouring cuts share a
little audio, so a word may be heard twice: that cost is part of what is measured.

Turns come from the diarizer (what production would have) or from the reference
(an upper bound: perfect diarization).
"""

import io
import wave
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import BinaryIO

import numpy as np

from smriti_worker.asr import (
    SAMPLE_RATE,
    AsrResult,
    AsrSegment,
    Transcriber,
    decode_stream,
    split_stream,
)
from smriti_worker.diarization import SpeakerTurn

PAD_MS = 200
MERGE_GAP_MS = 1000
MAX_CUT_MS = 30_000
# A long turn is split at its quietest 100 ms within the last SPLIT_SEARCH_MS.
SPLIT_SEARCH_MS = 10_000


@dataclass(frozen=True)
class Cut:
    start_ms: int  # padded
    end_ms: int
    speaker: int
    turn_start_ms: int  # unpadded, for speaker attribution
    turn_end_ms: int


def merge_turns(turns: Sequence[SpeakerTurn], gap_ms: int = MERGE_GAP_MS) -> list[SpeakerTurn]:
    merged: list[SpeakerTurn] = []
    for turn in sorted(turns, key=lambda t: (t.start_ms, t.end_ms)):
        last = merged[-1] if merged else None
        if last and last.speaker == turn.speaker and turn.start_ms - last.end_ms <= gap_ms:
            merged[-1] = SpeakerTurn(last.start_ms, max(last.end_ms, turn.end_ms), last.speaker)
        else:
            merged.append(turn)
    return merged


def plan_cuts(
    turns: Sequence[SpeakerTurn],
    samples: np.ndarray,
    *,
    pad_ms: int = PAD_MS,
    gap_ms: int = MERGE_GAP_MS,
    max_ms: int = MAX_CUT_MS,
) -> list[Cut]:
    """Padded cuts of at most `max_ms` (+ padding), from merged turns."""
    audio_ms = len(samples) * 1000 // SAMPLE_RATE
    per_ms = SAMPLE_RATE // 1000
    cuts: list[Cut] = []
    for turn in merge_turns(turns, gap_ms):
        start, end = max(0, turn.start_ms), min(audio_ms, turn.end_ms)
        if end <= start:
            continue
        span = samples[start * per_ms : end * per_ms]
        pieces = split_stream(
            [span],
            piece_samples=max_ms * per_ms,
            search_samples=SPLIT_SEARCH_MS * per_ms,
            frame_samples=100 * per_ms,
        )
        for offset, piece in pieces:
            p_start = start + offset // per_ms
            p_end = p_start + len(piece) // per_ms
            cuts.append(
                Cut(
                    max(0, p_start - pad_ms),
                    min(audio_ms, p_end + pad_ms),
                    turn.speaker,
                    p_start,
                    p_end,
                )
            )
    return cuts


def wav_bytes(samples: np.ndarray) -> io.BytesIO:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(samples.astype(np.int16).tobytes())
    buffer.seek(0)
    return buffer


def decode(audio: BinaryIO) -> np.ndarray:
    chunks = list(decode_stream(audio))
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)


def _shift(seg: AsrSegment, offset_ms: int) -> AsrSegment:
    return replace(
        seg,
        start_ms=seg.start_ms + offset_ms,
        end_ms=seg.end_ms + offset_ms,
        words=[
            replace(w, start_ms=w.start_ms + offset_ms, end_ms=w.end_ms + offset_ms)
            for w in seg.words
        ],
    )


def transcribe_turns(
    transcriber: Transcriber, samples: np.ndarray, cuts: Sequence[Cut]
) -> tuple[AsrResult, list[SpeakerTurn]]:
    """Every cut transcribed on its own, on the track's clock; plus the turns that
    give each word its speaker (the unpadded cuts)."""
    per_ms = SAMPLE_RATE // 1000
    segments: list[AsrSegment] = []
    languages: dict[str, int] = {}
    for cut in cuts:
        piece = samples[cut.start_ms * per_ms : cut.end_ms * per_ms]
        result = transcriber.transcribe(wav_bytes(piece))
        segments += [_shift(s, cut.start_ms) for s in result.segments if s.text]
        if result.language:
            languages[result.language] = (
                languages.get(result.language, 0) + cut.end_ms - cut.start_ms
            )
    language = max(languages, key=languages.__getitem__) if languages else None
    labels = [SpeakerTurn(c.turn_start_ms, c.turn_end_ms, c.speaker) for c in cuts]
    duration = len(samples) * 1000 // SAMPLE_RATE
    asr = AsrResult(language, None, duration, sorted(segments, key=lambda s: s.start_ms))
    return asr, labels

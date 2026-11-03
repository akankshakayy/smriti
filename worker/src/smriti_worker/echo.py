"""Echo of the system track on the mic track (online meetings without headphones).

The laptop speakers play the remote side (the system track) and the mic picks
it up again, a little later and changed by the room. Transcribed, that echo
duplicates the remote lines under a second label. This module finds where the
mic is mostly such echo, so the diarized version can leave it out (the raw
version keeps everything, CLAUDE.md rule 2).

Method: loudness envelopes (log energy in 10 ms frames) of both tracks, which
survive the speaker-to-mic path much better than waveforms do. The playback
delay is estimated once over the whole meeting (it hardly changes); then each
window of the mic gets the normalized cross-correlation with the system
envelope at that delay (± a little). A window at or above ECHO_THRESHOLD, while
the system track is playing, is echo. When the local person talks over the
remote side the mic is a mix, correlation drops and the speech is kept: the
detector errs on the side of keeping speech.
"""

from dataclasses import dataclass
from typing import BinaryIO

import numpy as np
from numpy.typing import NDArray

from smriti_backend.settings import Settings

SAMPLE_RATE = 16_000
FRAME_MS = 10
# Envelope range kept below a track's loud level (its 95th percentile frame).
DYNAMIC_RANGE_DB = 40.0
# ... and not below its own noise floor (10th percentile) plus this: frame-to-frame
# jitter of background noise is not a signal.
NOISE_MARGIN_DB = 6.0
# A frame is "active" this far above the track's noise floor (its 10th percentile).
ACTIVE_ABOVE_FLOOR_DB = 10.0
# The share of a window the system track must be active for it to count as echo.
MIN_SYSTEM_ACTIVE = 0.3
# The delay search per window around the meeting's delay, in frames (±30 ms).
DELAY_TOLERANCE_FRAMES = 3

Envelope = NDArray[np.float64]


@dataclass(frozen=True)
class EchoConfig:
    enabled: bool = True
    threshold: float = 0.8
    max_delay_ms: int = 500
    window_ms: int = 1000
    hop_ms: int = 250

    @classmethod
    def from_settings(cls, settings: Settings) -> "EchoConfig":
        return cls(
            enabled=settings.echo_removal_enabled,
            threshold=settings.echo_threshold,
            max_delay_ms=settings.echo_max_delay_ms,
            window_ms=settings.echo_window_ms,
        )


@dataclass(frozen=True)
class EchoRegion:
    start_ms: int
    end_ms: int
    # Highest window correlation inside the region.
    score: float

    def to_dict(self) -> dict[str, float | int]:
        return {"start_ms": self.start_ms, "end_ms": self.end_ms, "score": round(self.score, 3)}


@dataclass(frozen=True)
class EchoAnalysis:
    delay_ms: int | None  # None: nothing to compare (a track is silent or missing)
    regions: list[EchoRegion]


def decode(audio: BinaryIO) -> NDArray[np.float32]:
    import av
    from faster_whisper.audio import decode_audio

    from smriti_worker.asr import UnreadableAudioError

    try:
        return decode_audio(audio, sampling_rate=SAMPLE_RATE)
    except av.error.InvalidDataError as exc:
        raise UnreadableAudioError(str(exc)) from exc


def envelope(samples: NDArray[np.floating], sample_rate: int = SAMPLE_RATE) -> Envelope:
    """Log energy (dB) of each 10 ms frame."""
    frame = sample_rate * FRAME_MS // 1000
    n = len(samples) // frame
    if n == 0:
        return np.zeros(0)
    frames = np.asarray(samples[: n * frame], dtype=np.float64).reshape(n, frame)
    env = 10 * np.log10(np.mean(frames**2, axis=1) + 1e-10)
    # Only the top DYNAMIC_RANGE_DB matter: below that is silence, whether digital
    # (system track) or room noise and reverb tails (mic), and should not decide
    # whether the two tracks move together.
    floor = max(np.percentile(env, 95) - DYNAMIC_RANGE_DB, np.percentile(env, 10) + NOISE_MARGIN_DB)
    return np.maximum(env, floor)


def active(env: Envelope) -> NDArray[np.bool_]:
    if len(env) == 0:
        return np.zeros(0, dtype=bool)
    return env > np.percentile(env, 10) + ACTIVE_ABOVE_FLOOR_DB


def _corr(a: Envelope, b: Envelope) -> float:
    a = a - a.mean()
    b = b - b.mean()
    denominator = np.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / denominator) if denominator > 1e-9 else 0.0


def _shifted(system: Envelope, delay: int, n: int) -> Envelope:
    """system delayed by `delay` frames, cut or padded (with its floor) to n frames."""
    floor = float(system.min()) if len(system) else 0.0
    out = np.full(n, floor)
    if delay < n:
        part = system[: n - delay]
        out[delay : delay + len(part)] = part
    return out


def meeting_delay(mic: Envelope, system: Envelope, max_delay_frames: int) -> int:
    """Frames by which the mic lags the system, from the whole meeting."""
    n = len(mic)
    playing = active(system)
    best, best_score = 0, -1.0
    for delay in range(max_delay_frames + 1):
        mask = _shifted(playing.astype(float), delay, n) > 0.5
        if mask.sum() < 10:
            continue
        score = _corr(mic[mask], _shifted(system, delay, n)[mask])
        if score > best_score:
            best, best_score = delay, score
    return best


def find_echo(mic: Envelope, system: Envelope, config: EchoConfig) -> EchoAnalysis:
    """Regions of the mic track that are echo of the system track."""
    if len(mic) == 0 or len(system) == 0 or not active(system).any():
        return EchoAnalysis(None, [])
    n = len(mic)
    max_delay = config.max_delay_ms // FRAME_MS
    delay = meeting_delay(mic, system, max_delay)
    delays = range(
        max(0, delay - DELAY_TOLERANCE_FRAMES), min(max_delay, delay + DELAY_TOLERANCE_FRAMES) + 1
    )
    candidates = [_shifted(system, d, n) for d in delays]
    playing = active(_shifted(system, delay, n))
    mic_active = active(mic)
    window = config.window_ms // FRAME_MS
    hop = config.hop_ms // FRAME_MS

    echo = np.zeros(n, dtype=bool)
    scores = np.zeros(n)
    starts = list(range(0, max(1, n - window + 1), hop))
    for k, start in enumerate(starts):
        end = min(n, start + window)
        if playing[start:end].mean() < MIN_SYSTEM_ACTIVE or not mic_active[start:end].any():
            continue
        score = max(_corr(mic[start:end], c[start:end]) for c in candidates)
        if score >= config.threshold:
            # A window decides only its middle hop (the first and last also their
            # outer edge), so echo does not bleed into speech next to it.
            middle = start + (window - hop) // 2
            lo = 0 if k == 0 else middle
            hi = n if k == len(starts) - 1 else min(n, middle + hop)
            echo[lo:hi] = True
            scores[lo:hi] = np.maximum(scores[lo:hi], score)

    regions: list[EchoRegion] = []
    i = 0
    while i < n:
        if not echo[i]:
            i += 1
            continue
        j = i
        while j < n and echo[j]:
            j += 1
        regions.append(EchoRegion(i * FRAME_MS, j * FRAME_MS, float(scores[i:j].max())))
        i = j
    return EchoAnalysis(delay * FRAME_MS, regions)


def echo_ms(regions: list[EchoRegion]) -> int:
    return sum(r.end_ms - r.start_ms for r in regions)

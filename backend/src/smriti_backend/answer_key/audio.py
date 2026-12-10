"""Short stretches of a meeting's audio for labelling mode (plan 10.54): a WAV clip
(16 kHz mono) and waveform peaks of any stretch up to MAX_CLIP_MS, decoded from the
stored track by seeking, so a phone never downloads a two-hour recording."""

from __future__ import annotations

import io
import wave
from array import array
from typing import BinaryIO

SAMPLE_RATE = 16000
MAX_CLIP_MS = 180_000


def decode_range(audio: BinaryIO, start_ms: int, end_ms: int) -> array:
    """int16 mono samples at 16 kHz from start_ms to end_ms."""
    import av

    out = array("h")
    want = int((end_ms - start_ms) * SAMPLE_RATE / 1000)
    start_s = start_ms / 1000
    with av.open(audio) as container:
        stream = next(s for s in container.streams if s.type == "audio")
        if start_ms > 0 and stream.time_base:
            container.seek(int(max(0.0, start_s - 1.0) / stream.time_base), stream=stream)
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        position: float | None = None  # seconds of the next resampled sample
        for frame in container.decode(stream):
            frame_time = float(frame.pts * stream.time_base) if frame.pts is not None else None
            for res in resampler.resample(frame):
                samples = array("h", bytes(res.planes[0])[: res.samples * 2])
                if position is None:
                    position = frame_time if frame_time is not None else 0.0
                begin = position
                position = begin + len(samples) / SAMPLE_RATE
                if position <= start_s:
                    continue
                skip = max(0, int(round((start_s - begin) * SAMPLE_RATE)))
                out.extend(samples[skip:])
                if len(out) >= want:
                    del out[want:]
                    return out
    return out


def wav_bytes(samples: array) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(samples.tobytes())
    return buf.getvalue()


def peaks(samples: array, bins: int) -> list[float]:
    """The loudest sample of each of `bins` equal slices, 0..1."""
    if not samples or bins <= 0:
        return []
    size = max(1, len(samples) // bins)
    out = []
    for i in range(0, len(samples), size):
        part = samples[i : i + size]
        out.append(round(max(max(part), -min(part)) / 32768, 3))
    return out[:bins]

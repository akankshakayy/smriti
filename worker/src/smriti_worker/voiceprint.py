"""Voiceprints (plan 10.12): one speaker embedding per person, from the diarization
embedding model we already run (DIARIZATION_EMBEDDING_MODEL, sherpa-onnx WeSpeaker),
on premises. Long audio is embedded in pieces of PIECE_SECONDS and averaged
(weighted by length), then L2-normalised, so cosine similarity is a dot product.
"""

import io
import math
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from smriti_backend.settings import Settings
from smriti_worker.asr import SAMPLE_RATE, decode_stream

if TYPE_CHECKING:
    import numpy as np

PIECE_SECONDS = 10.0
# Shorter pieces say little about a voice and are skipped (unless that is all there is).
MIN_PIECE_SECONDS = 1.5


def decode(audio: BinaryIO | bytes) -> "np.ndarray":
    """16 kHz mono int16 samples."""
    import numpy as np

    stream = io.BytesIO(audio) if isinstance(audio, bytes) else audio
    chunks = list(decode_stream(stream))
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)


Spans = list[tuple[int, int]]


def speech_spans(pcm: "np.ndarray") -> Spans:
    """Where the speech is in int16 16 kHz samples ([start, end) sample offsets;
    silences, breaths and background noise left out), found by the Silero voice
    activity detector that ships with faster-whisper (on premises)."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    if not len(pcm):
        return []
    audio = pcm.astype("float32") / 32768.0
    options = VadOptions(min_silence_duration_ms=300, speech_pad_ms=100)
    spans = get_speech_timestamps(audio, options, sampling_rate=SAMPLE_RATE)
    return [(int(span["start"]), int(span["end"])) for span in spans]


def take(pcm: "np.ndarray", spans: Spans) -> "np.ndarray":
    import numpy as np

    return np.concatenate([pcm[a:b] for a, b in spans]) if spans else pcm[:0]


def speech_only(pcm: "np.ndarray") -> "np.ndarray":
    """Only the speech in int16 16 kHz samples. Enrollment counts these seconds and
    makes the voiceprint from them alone."""
    return take(pcm, speech_spans(pcm))


FRAME_SECONDS = 0.05
FULL_SCALE = 32767
# A sample this close to full scale counts as clipped.
CLIP_LEVEL = int(0.99 * FULL_SCALE)
SILENCE_DBFS = -100.0


def _dbfs(power: float) -> float:
    return 10 * math.log10(power) if power > 0 else SILENCE_DBFS


# Less non-speech than this: the background noise is not measured (no check).
MIN_NOISE_SECONDS = 0.5


def measure(pcm: "np.ndarray", spans: Spans) -> dict[str, float | None]:
    """Numbers about an enrollment recording (never its audio): seconds of detected
    speech, the speech's loudness (RMS, dBFS), the share of speech samples at full
    scale (clipping), the background noise (median power of the 50 ms frames outside
    the speech, dBFS; None if there is too little of it) and speech above it
    (signal-to-noise, dB)."""
    import numpy as np

    speech = take(pcm, spans)
    if not len(speech):
        return {"speech_seconds": 0.0, "level_dbfs": SILENCE_DBFS, "clipping": 0.0,
                "noise_dbfs": None, "snr_db": None}  # fmt: skip
    norm = float(FULL_SCALE) ** 2
    level = _dbfs(float(np.mean(speech.astype("float64") ** 2)) / norm)
    clipping = float(np.mean(np.abs(speech.astype("int32")) >= CLIP_LEVEL))
    mask = np.ones(len(pcm), dtype=bool)
    for a, b in spans:
        mask[a:b] = False
    rest = pcm[mask].astype("float64")
    frame = int(FRAME_SECONDS * SAMPLE_RATE)
    noise: float | None = None
    if len(rest) >= MIN_NOISE_SECONDS * SAMPLE_RATE:
        rest = rest[: len(rest) // frame * frame]
        noise = round(
            _dbfs(float(np.median(np.mean(rest.reshape(-1, frame) ** 2, axis=1)) / norm)), 1
        )
    return {
        "speech_seconds": round(len(speech) / SAMPLE_RATE, 1),
        "level_dbfs": round(level, 1),
        "clipping": round(clipping, 4),
        "noise_dbfs": noise,
        "snr_db": None if noise is None else round(level - noise, 1),
    }


def judge(metrics: dict[str, float | None], settings: Settings) -> tuple[str, str | None]:
    """(quality, reason for the person or None): the first check that fails, in the
    order too short, too quiet, too loud (clipping), too noisy."""
    needed = settings.voice_enroll_min_speech_seconds
    seconds, level = float(metrics["speech_seconds"] or 0), float(metrics["level_dbfs"] or 0)
    clipping, snr = float(metrics["clipping"] or 0), metrics["snr_db"]
    if seconds < needed:
        return "too_short", (
            f"Too short: we heard about {seconds:.0f} s of speech and at "
            f"least {needed:.0f} s are needed. Record again and keep talking a little longer."
        )
    if level < settings.voice_quality_min_level_dbfs:
        return "too_quiet", (
            "Too quiet: your voice was very faint. Move closer to the microphone or "
            "turn its volume up, then record again."
        )
    if clipping > settings.voice_quality_max_clipping:
        return "too_loud", (
            "Too loud: the sound was distorted. Move a little away from the microphone "
            "or turn its volume down, then record again."
        )
    if snr is not None and snr < settings.voice_quality_min_snr_db:
        return "too_noisy", (
            "Too noisy: there was a lot of background sound. Record again somewhere quieter."
        )
    return "accepted", None


def normalise(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    return [v / norm for v in vector] if norm else list(vector)


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Of two normalised vectors."""
    return float(sum(x * y for x, y in zip(a, b, strict=True)))


def average(vectors: Sequence[Sequence[float]], weights: Sequence[float]) -> list[float]:
    total = sum(weights)
    dim = len(vectors[0])
    return normalise(
        [sum(v[i] * w for v, w in zip(vectors, weights, strict=True)) / total for i in range(dim)]
    )


class VoiceprintExtractor:
    def __init__(self, settings: Settings, model: Path | None = None) -> None:
        """`model`: another embedding model than the voiceprints' (10.70)."""
        self._settings = settings
        self._model = model or settings.diarization_embedding_model
        self._engine: object | None = None
        self._lock = threading.Lock()

    @property
    def model_name(self) -> str:
        return f"sherpa-onnx:{self._model.stem}"

    def _load(self) -> object:
        with self._lock:
            if self._engine is None:
                import sherpa_onnx

                s = self._settings
                if not self._model.is_file():
                    from smriti_worker.diarization import DiarizationModelMissingError

                    raise DiarizationModelMissingError(
                        f"{self._model} is missing: run make diarization-models"
                    )
                config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                    model=str(self._model),
                    num_threads=s.diarization_num_threads,
                    provider=s.diarization_device,
                )
                self._engine = sherpa_onnx.SpeakerEmbeddingExtractor(config)
            return self._engine

    def _piece(self, samples: "np.ndarray") -> list[float]:
        engine = self._load()
        stream = engine.create_stream()  # type: ignore[attr-defined]
        stream.accept_waveform(SAMPLE_RATE, samples)
        stream.input_finished()
        return list(engine.compute(stream))  # type: ignore[attr-defined]

    def embed(self, pcm: "np.ndarray") -> list[float] | None:
        """The voiceprint of int16 16 kHz samples (one voice), or None if empty."""
        audio = pcm.astype("float32") / 32768.0
        step = int(PIECE_SECONDS * SAMPLE_RATE)
        pieces = [audio[i : i + step] for i in range(0, len(audio), step)]
        kept = [p for p in pieces if len(p) >= MIN_PIECE_SECONDS * SAMPLE_RATE] or [
            p for p in pieces if len(p)
        ][:1]
        if not kept:
            return None
        return average([self._piece(p) for p in kept], [len(p) for p in kept])

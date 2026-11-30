"""Voiceprints (plan 10.12): one speaker embedding per person, from the diarization
embedding model we already run (DIARIZATION_EMBEDDING_MODEL, sherpa-onnx WeSpeaker),
on premises. Long audio is embedded in pieces of PIECE_SECONDS and averaged
(weighted by length), then L2-normalised, so cosine similarity is a dot product.
"""

import io
import math
import threading
from collections.abc import Sequence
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


def speech_only(pcm: "np.ndarray") -> "np.ndarray":
    """Only the speech in int16 16 kHz samples (silences, breaths and background
    noise removed), found by the Silero voice activity detector that ships with
    faster-whisper (on premises). Enrollment counts these seconds and makes the
    voiceprint from them alone."""
    import numpy as np
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    if not len(pcm):
        return pcm
    audio = pcm.astype("float32") / 32768.0
    options = VadOptions(min_silence_duration_ms=300, speech_pad_ms=100)
    spans = get_speech_timestamps(audio, options, sampling_rate=SAMPLE_RATE)
    if not spans:
        return pcm[:0]
    return np.concatenate([pcm[span["start"] : span["end"]] for span in spans])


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
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._engine: object | None = None
        self._lock = threading.Lock()

    @property
    def model_name(self) -> str:
        return f"sherpa-onnx:{self._settings.diarization_embedding_model.stem}"

    def _load(self) -> object:
        with self._lock:
            if self._engine is None:
                import sherpa_onnx

                s = self._settings
                if not s.diarization_embedding_model.is_file():
                    from smriti_worker.diarization import DiarizationModelMissingError

                    raise DiarizationModelMissingError(
                        f"{s.diarization_embedding_model} is missing: run make diarization-models"
                    )
                config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                    model=str(s.diarization_embedding_model),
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

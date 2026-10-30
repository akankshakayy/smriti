"""Speech recognition behind a small interface, so the engine can change without
touching the pipeline. Today: faster-whisper, configured entirely from settings
(model, device, compute type; CLAUDE.md rule 7). It runs locally; the model is
downloaded once into ASR_MODEL_DIR.
"""

import logging
import threading
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Any, BinaryIO, Protocol

from smriti_backend.settings import Settings, get_settings

if TYPE_CHECKING:
    from faster_whisper import WhisperModel

logger = logging.getLogger(__name__)


class UnreadableAudioError(ValueError):
    """The audio could not be decoded; retrying will not help."""


@dataclass(frozen=True)
class AsrWord:
    start_ms: int
    end_ms: int
    word: str
    probability: float


@dataclass(frozen=True)
class AsrSegment:
    start_ms: int
    end_ms: int
    text: str
    language: str | None  # None when detected per segment (not reported)
    avg_logprob: float
    no_speech_prob: float
    words: list[AsrWord] = field(default_factory=list)


@dataclass(frozen=True)
class AsrResult:
    language: str | None
    language_probability: float | None
    duration_ms: int
    segments: list[AsrSegment]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Transcriber(Protocol):
    @property
    def model_name(self) -> str:
        """Identifies the engine and model, e.g. "faster-whisper:large-v3"."""
        ...

    def transcribe(self, audio: BinaryIO) -> AsrResult: ...


def _ms(seconds: float) -> int:
    return round(seconds * 1000)


class FasterWhisperTranscriber:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._model: WhisperModel | None = None
        self._lock = threading.Lock()

    @property
    def model_name(self) -> str:
        return f"faster-whisper:{self._settings.asr_model}"

    def _load(self) -> "WhisperModel":
        # Loaded on first use: the worker starts fast, and stages that never
        # transcribe never pay for the model.
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                s = self._settings
                logger.info(
                    "loading ASR model %s on %s (%s)", s.asr_model, s.asr_device, s.asr_compute_type
                )
                s.asr_model_dir.mkdir(parents=True, exist_ok=True)
                self._model = WhisperModel(
                    s.asr_model,
                    device=s.asr_device,
                    compute_type=s.asr_compute_type,
                    cpu_threads=s.asr_cpu_threads,
                    download_root=str(s.asr_model_dir),
                )
            return self._model

    def transcribe(self, audio: BinaryIO) -> AsrResult:
        import av

        model = self._load()
        language = self._settings.asr_language
        try:
            segments, info = model.transcribe(
                audio,
                language=language,
                # Without a fixed language, detect it per segment: Hindi and
                # English switch mid-meeting (Hinglish).
                multilingual=language is None,
                beam_size=self._settings.asr_beam_size,
                vad_filter=True,
                # Word timings let speaker labels be aligned to words later.
                word_timestamps=True,
            )
            # `segments` is lazy: decoding happens while iterating.
            result = [
                AsrSegment(
                    start_ms=_ms(seg.start),
                    end_ms=_ms(seg.end),
                    text=seg.text.strip(),
                    # faster-whisper does not report per-segment detections, so
                    # the language is only known when it was fixed in config.
                    language=language,
                    avg_logprob=seg.avg_logprob,
                    no_speech_prob=seg.no_speech_prob,
                    words=[
                        AsrWord(_ms(w.start), _ms(w.end), w.word, w.probability)
                        for w in seg.words or []
                    ],
                )
                for seg in segments
            ]
        except av.error.InvalidDataError as exc:
            raise UnreadableAudioError(str(exc)) from exc
        return AsrResult(
            language=info.language,
            language_probability=info.language_probability,
            duration_ms=_ms(info.duration),
            segments=[s for s in result if s.text],
        )


@lru_cache
def get_transcriber() -> Transcriber:
    return FasterWhisperTranscriber(get_settings())

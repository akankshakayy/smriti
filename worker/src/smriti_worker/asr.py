"""Speech recognition behind a small interface, so the engine can change without
touching the pipeline. ASR_PROVIDER picks it: faster_whisper (default), configured
entirely from settings (model, device, compute type; CLAUDE.md rule 7), runs
locally and is downloaded once into ASR_MODEL_DIR; sarvam (`smriti_worker.sarvam`)
is a cloud service, development only and only for CLOUD_ALLOWED_RECORDINGS
(rule 1), checked by the transcribe stage before any audio is sent.

Whisper emits at most 224 new tokens per decoding window (WINDOW_TOKEN_LIMIT;
448 including any prompt). Its byte-level tokens cost about one token per
Devanagari character, so 30 seconds of fast Hindi speech needs more than that:
the window's text stops mid-word, the cut can split a multi-byte character
(decoded as U+FFFD), and the rest of the window's speech is skipped. So windows
are shorter (ASR_CHUNK_LENGTH_SECONDS, padded to the 30 s the model expects),
segments of a window that still reached the limit are flagged, and any U+FFFD
left by a split character is removed and counted instead of stored as text.
"""

import logging
import threading
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Any, BinaryIO, Protocol

from smriti_backend.settings import Settings, get_settings

if TYPE_CHECKING:
    from faster_whisper import WhisperModel
    from faster_whisper.transcribe import Segment

logger = logging.getLogger(__name__)

# What bytes.decode(errors="replace") leaves for an incomplete UTF-8 sequence.
REPLACEMENT_CHAR = "\ufffd"
# Most tokens Whisper (CTranslate2) generates for one window; a window whose
# segments add up to about this many was almost certainly cut off.
WINDOW_TOKEN_LIMIT = 224
WINDOW_TOKEN_MARGIN = 4


class UnreadableAudioError(ValueError):
    """The audio could not be decoded; retrying will not help."""


class ProviderUnavailable(Exception):
    """This provider cannot transcribe right now (plan 4.11); the next one in
    ASR_PROVIDERS may take over. `reason`: credits_exhausted | rate_limited | outage |
    not_configured."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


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
    # Whisper's decoder scores; None from engines that report none (Sarvam).
    avg_logprob: float | None
    no_speech_prob: float | None
    # Word timings and probabilities; empty from engines without them (Sarvam):
    # diarization then labels the whole segment, and no confidence is shown.
    words: list[AsrWord] = field(default_factory=list)
    # Tokens the model emitted for it.
    token_count: int | None = None
    # Its decoding window used up WINDOW_TOKEN_LIMIT: speech after it in that
    # window was probably skipped.
    window_token_limit_reached: bool = False
    # U+FFFD characters removed from the text: a multi-byte character split by
    # the decoder (see the module docstring).
    replacement_chars_removed: int = 0


@dataclass(frozen=True)
class AsrResult:
    language: str | None
    language_probability: float | None
    duration_ms: int
    segments: list[AsrSegment]
    # The engine's own reply, unmodified, when it is not already the segments above
    # (Sarvam's result JSON); kept in the raw output (rule 2).
    provider_output: dict[str, Any] | None = None
    # Audio seconds a paid provider bills for this track (Sarvam: per second), for
    # the credit meter; None for local engines.
    billed_seconds: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Transcriber(Protocol):
    """Also optional: `provider` (str, recorded on the transcript; default
    "faster_whisper") and `is_cloud` (bool: the stage checks rule 1 first)."""

    @property
    def model_name(self) -> str:
        """Identifies the engine and model, e.g. "faster-whisper:large-v3"."""
        ...

    def transcribe(self, audio: BinaryIO) -> AsrResult: ...


def _ms(seconds: float) -> int:
    return round(seconds * 1000)


def repair_decoded(text: str) -> tuple[str, int]:
    """`text` without U+FFFD, and how many were removed. Whisper decodes its byte
    tokens with errors="replace", so a character split across a decoding cut
    becomes U+FFFD; it carries no speech, only the damage."""
    removed = text.count(REPLACEMENT_CHAR)
    if not removed:
        return text, 0
    return " ".join(text.replace(REPLACEMENT_CHAR, "").split()), removed


def to_segments(segments: Iterable["Segment"], language: str | None) -> list[AsrSegment]:
    """Our records of faster-whisper's segments, flagging every segment of a
    decoding window (same `seek`) whose tokens reached WINDOW_TOKEN_LIMIT."""
    raw = list(segments)
    tokens_per_window: dict[int, int] = defaultdict(int)
    for seg in raw:
        tokens_per_window[seg.seek] += len(seg.tokens or [])
    full = {
        seek
        for seek, n in tokens_per_window.items()
        if n >= WINDOW_TOKEN_LIMIT - WINDOW_TOKEN_MARGIN
    }
    for seg in raw:
        if seg.seek in full:
            logger.warning(
                "ASR window at %.1fs reached the %d-token limit: speech may be cut off "
                "(lower ASR_CHUNK_LENGTH_SECONDS)",
                seg.start,
                WINDOW_TOKEN_LIMIT,
            )
            break
    return [to_segment(seg, language, window_full=seg.seek in full) for seg in raw]


def to_segment(seg: "Segment", language: str | None, window_full: bool = False) -> AsrSegment:
    """Our record of one faster-whisper segment."""
    text, removed = repair_decoded(seg.text.strip())
    words = []
    for w in seg.words or []:
        # Keep the word's own spacing (a leading space marks a word start).
        word = w.word.replace(REPLACEMENT_CHAR, "")
        if word.strip():  # a word that was only a split character is dropped
            words.append(AsrWord(_ms(w.start), _ms(w.end), word, w.probability))
    if removed:
        logger.warning(
            "ASR segment at %.1fs had %d broken character(s) (decoding cut), removed",
            seg.start,
            removed,
        )
    return AsrSegment(
        start_ms=_ms(seg.start),
        end_ms=_ms(seg.end),
        text=text,
        # faster-whisper does not report per-segment detections, so the
        # language is only known when it was fixed in config.
        language=language,
        avg_logprob=seg.avg_logprob,
        no_speech_prob=seg.no_speech_prob,
        words=words,
        token_count=len(seg.tokens) if seg.tokens is not None else None,
        window_token_limit_reached=window_full,
        replacement_chars_removed=removed,
    )


class FasterWhisperTranscriber:
    provider = "faster_whisper"
    is_cloud = False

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
                # Shorter windows keep Devanagari under the token limit (module docstring).
                chunk_length=self._settings.asr_chunk_length_seconds,
                condition_on_previous_text=self._settings.asr_condition_on_previous_text,
            )
            # `segments` is lazy: decoding happens while iterating.
            result = to_segments(segments, language)
        except av.error.InvalidDataError as exc:
            raise UnreadableAudioError(str(exc)) from exc
        return AsrResult(
            language=info.language,
            language_probability=info.language_probability,
            duration_ms=_ms(info.duration),
            segments=[s for s in result if s.text],
        )


def build_transcriber(settings: Settings) -> Transcriber:
    """The recognizer ASR_PROVIDER names."""
    if settings.asr_provider == "sarvam":
        from smriti_worker.sarvam import SarvamTranscriber

        return SarvamTranscriber(settings)
    return FasterWhisperTranscriber(settings)


class UnconfiguredTranscriber:
    """A provider in the chain that could not be set up (e.g. Sarvam without a key):
    it reports itself unavailable, so the next provider takes over."""

    is_cloud = False

    def __init__(self, provider: str, error: str) -> None:
        self.provider, self.error = provider, error

    @property
    def model_name(self) -> str:
        return f"{self.provider}:unconfigured"

    def transcribe(self, audio: BinaryIO) -> AsrResult:
        raise ProviderUnavailable("not_configured", self.error)


def build_chain(settings: Settings, names: Sequence[str] | None = None) -> list[Transcriber]:
    """The recognizers to try in order: `names` (an explicit request, e.g.
    re-transcribe with Sarvam) or ASR_PROVIDERS (plan 4.11)."""
    chain: list[Transcriber] = []
    for name in names or settings.asr_chain:
        try:
            chain.append(build_transcriber(settings.model_copy(update={"asr_provider": name})))
        except Exception as exc:  # e.g. SarvamConfigError: no key
            logger.error("ASR provider %s is not usable: %s", name, exc)
            chain.append(UnconfiguredTranscriber(name, f"{type(exc).__name__}: {exc}"))
    return chain


def provider_of(transcriber: Transcriber) -> str:
    return str(getattr(transcriber, "provider", "faster_whisper"))


@lru_cache
def get_transcriber() -> Transcriber:
    return build_transcriber(get_settings())

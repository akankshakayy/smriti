"""What the candidate recognizers share: on-prem weights at a pinned revision, torch
settings, and transcription in windows no longer than the models were trained on.

All candidates are trained on clips of at most 30 s (CANDIDATE_MAX_WINDOW_SECONDS),
and a longer input makes them truncate or loop. So a track is cut into pieces of at
most that length at the quietest 100 ms near each boundary (asr.split_stream), and
each piece is decoded on its own and becomes one segment with the piece's times.
A piece whose decode ran out of tokens (Whisper: no end-of-text before the limit) is
split in two at its quietest moment and decoded again, at most MAX_RESPLITS deep;
if it still runs out, its segment is flagged window_token_limit_reached.

These engines give no word timings and no confidences, so segments have no `words`
(as with Sarvam): diarization labels whole segments.
"""

import logging
import resource
import threading
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

from smriti_backend.settings import Settings
from smriti_worker.asr import (
    SAMPLE_RATE,
    AsrResult,
    AsrSegment,
    _quietest_cut,
    decode_stream,
    repair_decoded,
    split_stream,
)

if TYPE_CHECKING:
    import numpy as np

logger = logging.getLogger(__name__)

# A piece is cut at its quietest QUIET_FRAME_MS within the last SEARCH_SECONDS.
SEARCH_SECONDS = 10.0
QUIET_FRAME_MS = 100
MAX_RESPLITS = 2
# A piece shorter than this is never split again.
MIN_RESPLIT_SECONDS = 4.0
# Repository files never needed here.
IGNORED_FILES = ["nemo/*", "*.nemo", "*.png"]


def peak_memory_mb() -> float:
    """This process's peak resident memory so far (Linux reports KiB)."""
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def snapshot(repo: str, revision: str, settings: Settings) -> Path:
    """The model repository at exactly `revision`, downloaded once into
    CANDIDATE_MODEL_DIR (a gated one needs HF_TOKEN). Weights only travel inwards."""
    from huggingface_hub import snapshot_download

    settings.candidate_model_dir.mkdir(parents=True, exist_ok=True)
    token = settings.hf_token.get_secret_value() if settings.hf_token else None
    return Path(
        snapshot_download(
            repo_id=repo,
            revision=revision,
            token=token,
            cache_dir=str(settings.candidate_model_dir),
            # Indic-Transcribe also ships a NeMo copy of the same weights (4.9 GB).
            ignore_patterns=IGNORED_FILES,
        )
    )


def torch_setup(settings: Settings) -> tuple[Any, Any]:
    """(torch module, dtype), with CANDIDATE_THREADS applied."""
    import torch

    if settings.candidate_threads:
        torch.set_num_threads(settings.candidate_threads)
    return torch, getattr(torch, settings.candidate_dtype)


def decode_pcm(audio: BinaryIO) -> "np.ndarray":
    """The whole track as 16 kHz mono int16 samples (candidate tracks are short)."""
    import numpy as np

    chunks = list(decode_stream(audio))
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)


class WindowedTranscriber(ABC):
    """A recognizer that hears at most CANDIDATE_MAX_WINDOW_SECONDS at a time."""

    provider: str
    is_cloud = False

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._lock = threading.Lock()
        self._loaded = False

    @property
    @abstractmethod
    def model_name(self) -> str: ...

    @abstractmethod
    def _load_model(self) -> None:
        """Download (once) and load the weights."""

    @abstractmethod
    def _decode_window(
        self, samples: "np.ndarray"
    ) -> tuple[str, bool] | tuple[str, bool, float | None]:
        """(text, ran out of tokens) for float32 samples in [-1, 1], <= the max window;
        an engine that knows its tokens' probabilities adds their mean log-probability
        (10.37: the line's confidence)."""

    def load(self) -> None:
        with self._lock:
            if not self._loaded:
                self._load_model()
                self._loaded = True

    def transcribe(self, audio: BinaryIO) -> AsrResult:
        self.load()
        pcm = decode_pcm(audio)
        s = self._settings
        segments: list[AsrSegment] = []
        pieces = split_stream(
            [pcm],
            piece_samples=round(s.candidate_max_window_seconds * SAMPLE_RATE),
            search_samples=round(SEARCH_SECONDS * SAMPLE_RATE),
            frame_samples=QUIET_FRAME_MS * SAMPLE_RATE // 1000,
        )
        for offset, piece in pieces:
            segments += self._decode_piece(piece, offset, 0)
        return AsrResult(
            language=s.candidate_language,
            language_probability=None,
            duration_ms=len(pcm) * 1000 // SAMPLE_RATE,
            segments=segments,
        )

    def _decode_piece(self, piece: "np.ndarray", offset: int, depth: int) -> list[AsrSegment]:
        if not len(piece):
            return []
        decoded = self._decode_window(piece.astype("float32") / 32768.0)
        text, full = decoded[0], decoded[1]
        avg_logprob = decoded[2] if len(decoded) > 2 else None  # type: ignore[misc]
        if full and depth < MAX_RESPLITS and len(piece) > MIN_RESPLIT_SECONDS * SAMPLE_RATE:
            third = len(piece) // 3
            cut = _quietest_cut(piece, third, 2 * third, QUIET_FRAME_MS * SAMPLE_RATE // 1000)
            logger.info(
                "%s ran out of tokens on %.1f s at %.1f s: decoding it in two",
                self.provider,
                len(piece) / SAMPLE_RATE,
                offset / SAMPLE_RATE,
            )
            return self._decode_piece(piece[:cut], offset, depth + 1) + self._decode_piece(
                piece[cut:], offset + cut, depth + 1
            )
        text, removed = repair_decoded(" ".join(text.split()))
        if not text:
            return []
        return [
            AsrSegment(
                start_ms=offset * 1000 // SAMPLE_RATE,
                end_ms=(offset + len(piece)) * 1000 // SAMPLE_RATE,
                text=text,
                language=self._settings.candidate_language,
                avg_logprob=avg_logprob,
                no_speech_prob=None,
                window_token_limit_reached=full,
                replacement_chars_removed=removed,
            )
        ]

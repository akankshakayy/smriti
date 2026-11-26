"""Indic-Transcribe (Bodhan AI + AI4Bharat; Indic Open Model License v1.0, gated on
Hugging Face): Canary-1B-v2 fine-tunes. core writes the native script; flex also has
mixed-script output (INDIC_TRANSCRIBE_FLEX_MODE, default "mixed": Hindi in Devanagari,
English words and numerals in Latin).

The model code ships inside the repository: `IndicTranscribe.from_pretrained(dir)`,
then `asr(path, lang=..., [mode=...])` as the model card documents. That code runs
here, so the revision is pinned and the code is read before a new revision is used.
The model card says: single speaker, clips up to 30 s (it refuses > 45 s), and pass
the language (its language ID is weak for Hindi), so windows are capped as for every
candidate and CANDIDATE_LANGUAGE is always passed. Its own long-audio helper is not
used: it returns text without times. Only one variant can be loaded per process (both
ship a module named indic_transcribe).
"""

import inspect
import logging
import sys
import tempfile
import wave
from pathlib import Path
from typing import TYPE_CHECKING, Any

from smriti_backend.settings import Settings
from smriti_worker.candidates.base import WindowedTranscriber, snapshot, torch_setup

if TYPE_CHECKING:
    import numpy as np

logger = logging.getLogger(__name__)

VARIANTS = ("core", "flex")


class IndicTranscribeTranscriber(WindowedTranscriber):
    def __init__(self, settings: Settings, variant: str) -> None:
        if variant not in VARIANTS:
            raise ValueError(f"Indic-Transcribe variant must be one of {VARIANTS}")
        super().__init__(settings)
        self.variant = variant
        self.provider = f"indic_transcribe_{variant}"
        self._asr: Any = None

    @property
    def repo(self) -> tuple[str, str]:
        s = self._settings
        if self.variant == "core":
            return s.indic_transcribe_core_model, s.indic_transcribe_core_revision
        return s.indic_transcribe_flex_model, s.indic_transcribe_flex_revision

    @property
    def mode(self) -> str | None:
        return self._settings.indic_transcribe_flex_mode if self.variant == "flex" else None

    @property
    def model_name(self) -> str:
        repo, revision = self.repo
        s = self._settings
        mode = f" {self.mode}" if self.mode else ""
        return (
            f"indic-transcribe:{repo}@{revision[:12]}{mode} "
            f"({s.candidate_device}, {s.candidate_dtype})"
        )

    def _load_model(self) -> None:
        loaded = sys.modules.get("indic_transcribe")
        if loaded is not None and getattr(loaded, "_smriti_variant", None) != self.variant:
            raise RuntimeError("another Indic-Transcribe variant is loaded in this process")
        s = self._settings
        torch, dtype = torch_setup(s)
        repo, revision = self.repo
        path = snapshot(repo, revision, s)
        sys.path.insert(0, str(path))  # the model code ships inside the download
        import indic_transcribe

        indic_transcribe._smriti_variant = self.variant  # type: ignore[attr-defined]
        loader = indic_transcribe.IndicTranscribe.from_pretrained
        accepted = inspect.signature(loader).parameters
        options: dict[str, Any] = {}
        if "device" in accepted:
            options["device"] = s.candidate_device
        if "dtype" in accepted:
            options["dtype"] = dtype
        elif "torch_dtype" in accepted:
            options["torch_dtype"] = dtype
        logger.info("loading %s (%s)", self.model_name, ", ".join(options) or "defaults")
        self._asr = loader(str(path), **options)
        self._torch = torch

    def _decode_window(self, samples: "np.ndarray") -> tuple[str, bool]:
        import numpy as np

        options: dict[str, Any] = {"lang": self._settings.candidate_language}
        if self.mode:
            options["mode"] = self.mode
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "piece.wav"
            with wave.open(str(wav), "wb") as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(16_000)
                out.writeframes((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())
            with self._torch.no_grad():
                text = self._asr(str(wav), **options)
        return str(text), False

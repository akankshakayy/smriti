"""Tiron (Trelis/tiron + the TrelisResearch/tiron harness, Apache-2.0) used as a
DIARIZER only: it transcribes and attributes speech per 30 s window, and the harness
links speakers across windows with ECAPA voice embeddings. Smriti keeps its speaker
segments and times and discards its text (docs/stt-plan.md: good at who spoke when,
weak at what was said in Hindi).

The harness loads the checkpoint from a local snapshot at TIRON_REVISION (so the
revision is pinned) and the ECAPA encoder (speechbrain/spkrec-ecapa-voxceleb) on
first use. CANDIDATE_LANGUAGE is passed as the language token.
"""

import logging
from typing import Any, BinaryIO

from smriti_backend.settings import Settings
from smriti_worker.candidates.base import decode_pcm, snapshot, torch_setup
from smriti_worker.diarization import SpeakerTurn

logger = logging.getLogger(__name__)


def turns_from_segments(segments: list[dict[str, Any]]) -> list[SpeakerTurn]:
    """The harness's {"speaker": "SPEAKER_00", "start": s, "end": s, "text": ...}
    segments as speaker turns (0-based speaker numbers), text dropped."""
    turns = []
    for seg in segments:
        label = str(seg["speaker"])
        number = int(label.rsplit("_", 1)[1])
        start, end = round(float(seg["start"]) * 1000), round(float(seg["end"]) * 1000)
        if end > start:
            turns.append(SpeakerTurn(start, end, number))
    return sorted(turns, key=lambda t: (t.start_ms, t.end_ms))


class TironDiarizer:
    provider = "tiron"

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._engine: Any = None

    @property
    def model_name(self) -> str:
        s = self._settings
        return f"tiron:{s.tiron_model}@{s.tiron_revision[:12]} (text discarded)"

    def _load(self) -> Any:  # noqa: ANN401 - the harness's engine
        if self._engine is None:
            from tiron import TironEngine

            s = self._settings
            torch_setup(s)
            path = snapshot(s.tiron_model, s.tiron_revision, s)
            logger.info("loading %s on %s", self.model_name, s.candidate_device)
            self._engine = TironEngine(
                model_id=str(path), device=s.candidate_device, dtype=s.candidate_dtype
            )
        return self._engine

    def diarize(self, audio: BinaryIO) -> list[SpeakerTurn]:
        engine = self._load()
        samples = decode_pcm(audio).astype("float32") / 32768.0
        result = engine.transcribe(samples, language=self._settings.candidate_language)
        return turns_from_segments(result["segments"])

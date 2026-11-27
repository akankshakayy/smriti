"""Open-source speech-to-text candidates under evaluation (plan 4.13, docs/stt-plan.md).

Each one implements the same interfaces as the pipeline's engines (`Transcriber` in
smriti_worker.asr, `Diarizer` in smriti_worker.diarization), so `make eval` and the
golden drafts can run them side by side with faster-whisper. They are NOT wired into
the transcribe stage: choosing one for production is plan 4.14, after the scores.

- tara: Trelis/tara (Whisper large-v3 fine-tune, Apache-2.0), Hindi mixed-code mode.
- indic_transcribe_core / indic_transcribe_flex: Bodhan AI + AI4Bharat (Canary-1B-v2
  fine-tunes, Indic Open Model License v1.0, gated); flex in its mixed-script mode.
- indic_conformer: AI4Bharat IndicConformer multilingual 600M (MIT, gated; ONNX graphs
  run by onnxruntime), the smaller model.
- tiron (diarizer only): Trelis/tiron + the TrelisResearch/tiron harness (Apache-2.0);
  its speaker turns are kept and its text is discarded.

Everything runs on premises (CLAUDE.md rule 1): the weights are downloaded once at a
pinned revision (settings: *_MODEL, *_REVISION) and no audio leaves the machine. The
heavy packages (torch, transformers, the tiron harness) are not part of the uv
workspace: scripts/stt_candidates/requirements.txt installs them where the evaluation
runs, and every import is lazy so the worker never needs them.
"""

from smriti_backend.settings import Settings
from smriti_worker.asr import Transcriber
from smriti_worker.diarization import Diarizer

CANDIDATE_ASR_PROVIDERS = (
    "tara",
    "indic_transcribe_core",
    "indic_transcribe_flex",
    "indic_conformer",
)
CANDIDATE_DIARIZERS = ("tiron",)


def build_candidate_transcriber(name: str, settings: Settings) -> Transcriber:
    if name == "tara":
        from smriti_worker.candidates.tara import TaraTranscriber

        return TaraTranscriber(settings)
    if name in ("indic_transcribe_core", "indic_transcribe_flex"):
        from smriti_worker.candidates.indic import IndicTranscribeTranscriber

        return IndicTranscribeTranscriber(settings, variant=name.rsplit("_", 1)[1])
    if name == "indic_conformer":
        from smriti_worker.candidates.indic_conformer import IndicConformerTranscriber

        return IndicConformerTranscriber(settings)
    raise ValueError(f"unknown candidate recognizer {name!r}")


def build_candidate_diarizer(name: str, settings: Settings) -> Diarizer:
    if name == "tiron":
        from smriti_worker.candidates.tiron import TironDiarizer

        return TironDiarizer(settings)
    raise ValueError(f"unknown candidate diarizer {name!r}")

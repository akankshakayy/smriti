"""AI4Bharat IndicConformer, multilingual 600M (MIT licence; gated on Hugging Face:
the HF_TOKEN account must accept its conditions). A Conformer with CTC and RNNT
heads for 22 Indian languages (Hindi and Bengali included; English is NOT one of
them, so English words in Hinglish come out in Devanagari or are missed).

The repository ships its model as ONNX graphs plus a TorchScript preprocessor, and
the Python code that runs them (`trust_remote_code`): `AutoModel.from_pretrained`,
then `model(wav, lang, "ctc" | "rnnt")` with a (1, samples) 16 kHz float tensor
(model card). That code runs here, so the revision is pinned
(INDIC_CONFORMER_REVISION) and the code is read before a new revision is used. The
card gives no length limit and no timestamps, so windows are capped as for every
candidate (CANDIDATE_MAX_WINDOW_SECONDS) and CANDIDATE_LANGUAGE is passed.
"""

import logging
from typing import TYPE_CHECKING, Any

from smriti_backend.settings import Settings
from smriti_worker.candidates.base import WindowedTranscriber, snapshot, torch_setup

if TYPE_CHECKING:
    import numpy as np

logger = logging.getLogger(__name__)


class IndicConformerTranscriber(WindowedTranscriber):
    provider = "indic_conformer"

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self._model: Any = None

    @property
    def model_name(self) -> str:
        s = self._settings
        return (
            f"indic-conformer:{s.indic_conformer_model}@{s.indic_conformer_revision[:12]} "
            f"{s.indic_conformer_decoder} (cpu, onnxruntime)"
        )

    def _load_model(self) -> None:
        from transformers import AutoModel

        s = self._settings
        torch_setup(s)
        path = snapshot(s.indic_conformer_model, s.indic_conformer_revision, s)
        logger.info("loading %s", self.model_name)
        self._model = AutoModel.from_pretrained(str(path), trust_remote_code=True)

    def _decode_window(self, samples: "np.ndarray") -> tuple[str, bool]:
        import torch

        wav = torch.from_numpy(samples).unsqueeze(0)  # (1, samples) at 16 kHz
        s = self._settings
        with torch.inference_mode():
            text = self._model(wav, s.candidate_language, s.indic_conformer_decoder)
        return str(text), False

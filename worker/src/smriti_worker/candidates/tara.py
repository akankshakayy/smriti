"""Tara (Trelis/tara, Apache-2.0): Whisper large-v3 fine-tuned for Hindi and Hinglish.

Decoded as its model card shows, in the mixed-code mode (Hindi in Devanagari, English
words in Latin): the decoder starts from
<|startoftranscript|><|hi|><|mixedcode|><|transcribe|><|notimestamps|>, greedy, at most
448 tokens in all. CANDIDATE_LANGUAGE gives the language token. Whisper's default
suppression and forced ids are switched off so only this prefix steers it (as the
Trelis harness does). A decode that used its whole token budget ran out of tokens.
"""

import logging
from typing import TYPE_CHECKING, Any

from smriti_backend.settings import Settings
from smriti_worker.candidates.base import WindowedTranscriber, snapshot, torch_setup

if TYPE_CHECKING:
    import numpy as np

logger = logging.getLogger(__name__)

# Whisper's decoder length (prompt + generated tokens).
MAX_TARGET_POSITIONS = 448
MIXED_CODE_TOKEN = "<|mixedcode|>"


def prompt_tokens(tokenizer: Any, language: str) -> list[int]:  # noqa: ANN401 - HF tokenizer
    names = [
        "<|startoftranscript|>",
        f"<|{language}|>",
        MIXED_CODE_TOKEN,
        "<|transcribe|>",
        "<|notimestamps|>",
    ]
    ids = [tokenizer.convert_tokens_to_ids(n) for n in names]
    missing = [
        n for n, i in zip(names, ids, strict=True) if i is None or i == tokenizer.unk_token_id
    ]
    if missing:
        raise RuntimeError(f"Tara's tokenizer lacks {missing}")
    return [int(i) for i in ids]


def generated_part(output: list[int], prompt: list[int]) -> list[int]:
    """The tokens generate() added after the prompt (it returns both)."""
    return output[len(prompt) :] if output[: len(prompt)] == prompt else output


def used_up(tokens: list[int], budget: int, eot: int) -> bool:
    """The decode stopped because it ran out of tokens, not because it finished.
    transformers strips <|endoftext|> from Whisper's output, so its absence proves
    nothing; a decode that produced the whole budget (without ending) ran out."""
    generated = [t for t in tokens if t != eot]
    return len(generated) >= budget and (not tokens or tokens[-1] != eot)


def disable_whisper_defaults(model: Any) -> None:  # noqa: ANN401 - HF model
    """Let the explicit prompt alone steer decoding (no forced ids, no suppression)."""
    model.config.forced_decoder_ids = None
    model.config.suppress_tokens = []
    model.config.begin_suppress_tokens = []
    generation = model.generation_config
    generation.forced_decoder_ids = None
    generation.language = None
    generation.task = None
    generation.suppress_tokens = None
    generation.begin_suppress_tokens = None
    if hasattr(generation, "no_timestamps_token_id"):
        delattr(generation, "no_timestamps_token_id")
    generation.no_speech_threshold = None


class TaraTranscriber(WindowedTranscriber):
    provider = "tara"

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self._model: Any = None
        self._processor: Any = None
        self._prompt: list[int] = []
        self._eot = -1

    @property
    def model_name(self) -> str:
        s = self._settings
        return (
            f"tara:{s.tara_model}@{s.tara_revision[:12]} mixedcode "
            f"({s.candidate_device}, {s.candidate_dtype})"
        )

    def _load_model(self) -> None:
        from transformers import WhisperForConditionalGeneration, WhisperProcessor

        s = self._settings
        torch, dtype = torch_setup(s)
        path = snapshot(s.tara_model, s.tara_revision, s)
        logger.info("loading %s on %s", self.model_name, s.candidate_device)
        self._processor = WhisperProcessor.from_pretrained(path)
        model = WhisperForConditionalGeneration.from_pretrained(path, torch_dtype=dtype)
        self._model = model.to(s.candidate_device).eval()
        disable_whisper_defaults(self._model)
        tokenizer = self._processor.tokenizer
        self._prompt = prompt_tokens(tokenizer, s.candidate_language)
        self._eot = int(tokenizer.convert_tokens_to_ids("<|endoftext|>"))
        self._torch, self._dtype = torch, dtype

    def _decode_window(self, samples: "np.ndarray") -> tuple[str, bool]:
        torch, s = self._torch, self._settings
        budget = MAX_TARGET_POSITIONS - len(self._prompt)
        features = self._processor.feature_extractor(
            samples, sampling_rate=16_000, return_tensors="pt"
        ).input_features.to(s.candidate_device, self._dtype)
        with torch.no_grad():
            out = self._model.generate(
                input_features=features,
                decoder_input_ids=torch.tensor([self._prompt], device=s.candidate_device),
                max_new_tokens=budget,
                do_sample=False,
                num_beams=1,
            )
        tokens = generated_part(out[0].tolist(), self._prompt)
        ran_out = used_up(tokens, budget, self._eot)
        text = self._processor.tokenizer.decode(tokens, skip_special_tokens=True)
        return text, ran_out

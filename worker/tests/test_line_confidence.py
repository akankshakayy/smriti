"""Line confidence (plan 10.37): Indic-Transcribe's token probabilities become each
line's confidence, through the windowed transcriber, the worker's result and ingest.
torch and the model are stand-ins here (they follow the pinned wrapper's calls)."""

import contextlib
import math
import sys
import types
from typing import Any

import numpy as np
import pytest

from smriti_worker.candidates import indic
from smriti_worker.candidates.base import WindowedTranscriber
from smriti_worker.ingest import _result
from smriti_worker.transcribe import line_confidence


def test_confidence_is_the_geometric_mean_of_token_probabilities() -> None:
    assert line_confidence(None) is None
    assert line_confidence(math.log(0.8)) == 0.8
    assert line_confidence(0.0) == 1.0


class Rows:
    """Just enough of a tensor: [0], slicing and tolist()."""

    def __init__(self, rows: list[list[float]]) -> None:
        self.rows = rows

    def __getitem__(self, i: int) -> "Row":
        return Row(self.rows[i])


class Row:
    def __init__(self, values: list[float]) -> None:
        self.values = values

    def __getitem__(self, s: slice) -> "Row":
        return Row(self.values[s])

    def tolist(self) -> list[float]:
        return list(self.values)


PROMPT = [7, 50, 51]
TEXT_IDS = [101, 102, 103]
EOS = 3


class FakeTokenizer:
    def encode_prompt(self, lang: str, itn: bool, romanized: bool) -> list[int]:
        assert (lang, itn, romanized) == ("hi", False, False)
        return PROMPT

    def strip_prompt_and_trim(self, ids: list[int], prompt: list[int]) -> list[int]:
        assert ids[: len(prompt)] == prompt
        out = ids[len(prompt) :]
        while out and out[-1] == EOS:
            out = out[:-1]
        return out

    def decode(self, ids: list[int]) -> str:
        return "नमस्ते सब" if ids == TEXT_IDS else "?"


class FakeModel:
    def generate(self, **kw: Any) -> Any:  # noqa: ANN401
        assert kw["output_scores"] and kw["return_dict_in_generate"]
        assert kw["decoder_input_ids"] == [PROMPT]
        return types.SimpleNamespace(sequences=Rows([PROMPT + TEXT_IDS + [EOS]]), scores="s")

    def compute_transition_scores(
        self, sequences: object, scores: object, normalize_logits: bool
    ) -> Rows:
        assert normalize_logits
        # three text tokens, then end-of-text (not part of the text)
        return Rows([[math.log(0.9), math.log(0.8), math.log(0.5), math.log(0.01)]])


@pytest.fixture
def fake_torch(monkeypatch: pytest.MonkeyPatch) -> None:
    torch = types.ModuleType("torch")
    torch.tensor = lambda data, device=None: data  # type: ignore[attr-defined]
    torch.inference_mode = contextlib.nullcontext  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "torch", torch)
    wrapper = types.ModuleType("fake_indic_transcribe")
    wrapper.MODES = {"native": (False, False), "mixed": (True, False)}  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fake_indic_transcribe", wrapper)


def fake_asr() -> Any:  # noqa: ANN401
    cls = type("IndicTranscribe", (), {"__module__": "fake_indic_transcribe"})
    asr = cls()
    asr.model, asr.tokenizer, asr.device = FakeModel(), FakeTokenizer(), "cpu"
    asr._load = lambda samples: samples
    asr._features = lambda wav: ("feats", "mask")
    return asr


def test_scored_transcribe_averages_the_text_tokens_only(fake_torch: None) -> None:
    text, full, avg = indic.scored_transcribe(fake_asr(), np.zeros(16000), "hi", "native")
    assert (text, full) == ("नमस्ते सब", False)
    assert avg == pytest.approx((math.log(0.9) + math.log(0.8) + math.log(0.5)) / 3)


class Scored(WindowedTranscriber):
    provider = "scored"

    @property
    def model_name(self) -> str:
        return "scored"

    def _load_model(self) -> None:
        pass

    def _decode_window(self, samples: np.ndarray) -> tuple[str, bool, float | None]:
        return "kuch to bola", False, math.log(0.3)


class Plain(Scored):
    def _decode_window(self, samples: np.ndarray) -> tuple[str, bool]:  # type: ignore[override]
        return "kuch to bola", False


def test_the_windowed_transcriber_keeps_the_log_probability() -> None:
    from smriti_backend.settings import get_settings

    piece = (np.ones(16000) * 1000).astype(np.int16)
    [seg] = Scored(get_settings())._decode_piece(piece, 0, 0)
    assert seg.avg_logprob == pytest.approx(math.log(0.3))
    [plain] = Plain(get_settings())._decode_piece(piece, 0, 0)
    assert plain.avg_logprob is None


def test_ingest_reads_the_workers_log_probability() -> None:
    track = {
        "language": "hi",
        "duration_ms": 9000,
        "segments": [
            {"start_ms": 0, "end_ms": 4000, "text": "एक", "avg_logprob": -0.1},
            {"start_ms": 4000, "end_ms": 9000, "text": "दो"},  # an older worker: none
        ],
    }
    first, second = _result(track).segments
    assert first.avg_logprob == -0.1 and second.avg_logprob is None

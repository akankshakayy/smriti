"""Open-source candidate engines (plan 4.13), with the models replaced by fakes: the
windowing, Tara's prompt, Indic-Transcribe's call and Tiron's turns."""

import io
import re
import wave
from typing import Any

import numpy as np
import pytest

from smriti_backend.settings import Settings
from smriti_worker.asr import SAMPLE_RATE
from smriti_worker.candidates import (
    CANDIDATE_ASR_PROVIDERS,
    build_candidate_diarizer,
    build_candidate_transcriber,
)
from smriti_worker.candidates.base import WindowedTranscriber
from smriti_worker.candidates.indic import IndicTranscribeTranscriber
from smriti_worker.candidates.tara import (
    disable_whisper_defaults,
    generated_part,
    prompt_tokens,
    used_up,
)
from smriti_worker.candidates.tiron import TironDiarizer, turns_from_segments


def wav_bytes(samples: np.ndarray) -> io.BytesIO:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(samples.astype(np.int16).tobytes())
    buffer.seek(0)
    return buffer


def settings(**kw: Any) -> Settings:  # noqa: ANN401
    base: dict[str, Any] = {"postgres_password": "x", "jwt_secret": "x" * 40}
    return Settings(**{**base, **kw})  # type: ignore[arg-type]


def tone(seconds: float, quiet_at: float | None = None) -> np.ndarray:
    t = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
    x = (8000 * np.sin(2 * np.pi * 220 * t)).astype(np.int16)
    if quiet_at is not None:
        i = int(quiet_at * SAMPLE_RATE)
        x[i : i + SAMPLE_RATE // 5] = 0
    return x


class Recorder(WindowedTranscriber):
    provider = "fake"

    def __init__(self, s: Settings, full_over_s: float = 1e9) -> None:
        super().__init__(s)
        self.heard: list[float] = []
        self.full_over_s = full_over_s
        self.loads = 0

    @property
    def model_name(self) -> str:
        return "fake"

    def _load_model(self) -> None:
        self.loads += 1

    def _decode_window(self, samples: np.ndarray) -> tuple[str, bool]:
        seconds = len(samples) / SAMPLE_RATE
        self.heard.append(seconds)
        assert samples.dtype == np.float32 and np.abs(samples).max() <= 1
        return f"  words  {len(self.heard)} ", seconds > self.full_over_s


def test_no_window_is_longer_than_the_models_were_trained_on() -> None:
    s = settings(candidate_max_window_seconds=20)
    rec = Recorder(s)
    result = rec.transcribe(wav_bytes(tone(70, quiet_at=15)))
    assert rec.heard and max(rec.heard) <= 20.01
    assert sum(rec.heard) == pytest.approx(70, abs=0.01)
    # One segment per piece, on the track's clock, contiguous, text tidied.
    assert [seg.text for seg in result.segments] == [
        f"words {i + 1}" for i in range(len(rec.heard))
    ]
    assert result.segments[0].start_ms == 0
    for a, b in zip(result.segments, result.segments[1:], strict=False):
        assert a.end_ms == b.start_ms
    assert result.segments[-1].end_ms == pytest.approx(70_000, abs=2)
    assert result.language == "hi" and all(not seg.words for seg in result.segments)
    rec.transcribe(wav_bytes(tone(3)))
    assert rec.loads == 1  # loaded once


def test_a_window_that_runs_out_of_tokens_is_decoded_in_two() -> None:
    rec = Recorder(settings(candidate_max_window_seconds=29.5), full_over_s=13)
    result = rec.transcribe(wav_bytes(tone(28)))
    # 28 s ran out -> 9.3 + 18.7 s; 18.7 s runs out too -> 6.2 + 12.4 s.
    assert len(rec.heard) >= 3
    assert all(not seg.window_token_limit_reached for seg in result.segments)
    stubborn = Recorder(settings(), full_over_s=0)
    flagged = stubborn.transcribe(wav_bytes(tone(28)))
    assert len(stubborn.heard) == 1 + 2 + 4  # at most two splits deep
    assert all(seg.window_token_limit_reached for seg in flagged.segments)


class FakeTokenizer:
    unk_token_id = 0
    ids = {
        "<|startoftranscript|>": 50258,
        "<|hi|>": 50276,
        "<|mixedcode|>": 51866,
        "<|transcribe|>": 50360,
        "<|notimestamps|>": 50364,
    }

    def convert_tokens_to_ids(self, name: str) -> int:
        return self.ids.get(name, 0)


def test_tara_prompt_is_the_model_cards_mixed_code_prefix() -> None:
    assert prompt_tokens(FakeTokenizer(), "hi") == [50258, 50276, 51866, 50360, 50364]
    with pytest.raises(RuntimeError, match="<\\|xx\\|>"):
        prompt_tokens(FakeTokenizer(), "xx")
    assert generated_part([1, 2, 3, 4], [1, 2]) == [3, 4]
    assert generated_part([3, 4], [1, 2]) == [3, 4]
    # transformers strips <|endoftext|>: only a decode that filled its budget ran out.
    assert not used_up([5] * 100, 443, 50257)
    assert used_up([5] * 443, 443, 50257)
    assert not used_up([5] * 442 + [50257], 443, 50257)


def test_whisper_defaults_are_switched_off() -> None:
    class Bag:
        pass

    model = Bag()
    model.config = Bag()
    model.generation_config = Bag()
    model.generation_config.no_timestamps_token_id = 50364
    disable_whisper_defaults(model)
    assert model.config.forced_decoder_ids is None and model.config.suppress_tokens == []
    assert model.generation_config.language is None
    assert not hasattr(model.generation_config, "no_timestamps_token_id")


def test_indic_transcribe_passes_the_language_and_flex_its_mode(monkeypatch: Any) -> None:  # noqa: ANN401
    calls: list[dict[str, Any]] = []

    class FakeAsr:
        def __call__(self, path: str, **kw: Any) -> str:  # noqa: ANN401
            calls.append(kw)
            return "मैंने 5 files upload कीं"

    class NoGrad:
        def no_grad(self) -> Any:  # noqa: ANN401
            import contextlib

            return contextlib.nullcontext()

    for variant, expected in (("core", {"lang": "hi"}), ("flex", {"lang": "hi", "mode": "mixed"})):
        t = build_candidate_transcriber(f"indic_transcribe_{variant}", settings())
        assert isinstance(t, IndicTranscribeTranscriber) and t.provider.endswith(variant)
        t._asr, t._torch, t._loaded = FakeAsr(), NoGrad(), True
        result = t.transcribe(wav_bytes(tone(5)))
        assert calls[-1] == expected
        assert result.segments[0].text == "मैंने 5 files upload कीं"
    assert "mixed" in build_candidate_transcriber("indic_transcribe_flex", settings()).model_name
    with pytest.raises(ValueError):
        IndicTranscribeTranscriber(settings(), "lite")


def test_tiron_keeps_speaker_turns_and_drops_text() -> None:
    turns = turns_from_segments(
        [
            {"speaker": "SPEAKER_01", "start": 3.5, "end": 4.0, "text": "दूसरा"},
            {"speaker": "SPEAKER_00", "start": 0.02, "end": 2.96, "text": "पहला"},
            {"speaker": "SPEAKER_00", "start": 5.0, "end": 5.0, "text": "empty"},
        ]
    )
    assert [(t.start_ms, t.end_ms, t.speaker) for t in turns] == [(20, 2960, 0), (3500, 4000, 1)]
    assert not hasattr(turns[0], "text")

    class FakeEngine:
        def transcribe(self, samples: np.ndarray, language: str) -> dict[str, Any]:
            assert samples.dtype == np.float32 and language == "hi"
            return {"segments": [{"speaker": "SPEAKER_00", "start": 0, "end": 1, "text": "x"}]}

    d = build_candidate_diarizer("tiron", settings())
    assert isinstance(d, TironDiarizer) and "text discarded" in d.model_name
    d._engine = FakeEngine()
    assert [t.speaker for t in d.diarize(wav_bytes(tone(2)))] == [0]


def test_registry_and_pinned_revisions() -> None:
    assert CANDIDATE_ASR_PROVIDERS == ("tara", "indic_transcribe_core", "indic_transcribe_flex")
    with pytest.raises(ValueError):
        build_candidate_transcriber("whisper", settings())
    with pytest.raises(ValueError):
        build_candidate_diarizer("pyannote", settings())
    s = settings()
    for revision in (
        s.tara_revision,
        s.tiron_revision,
        s.indic_transcribe_core_revision,
        s.indic_transcribe_flex_revision,
    ):
        assert re.fullmatch(r"[0-9a-f]{40}", revision)  # an exact commit, never a branch
    assert all(not build_candidate_transcriber(n, s).is_cloud for n in CANDIDATE_ASR_PROVIDERS)

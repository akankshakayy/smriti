"""Candidate drafts of the golden calls, the diarizer comparison and the draft
coverage table (plan 4.13). Synthetic calls and fake engines only."""

import json
import wave
from pathlib import Path
from typing import Any, BinaryIO

import numpy as np
import pytest

from smriti_backend.settings import Settings
from smriti_eval import candidates, draft_coverage
from smriti_eval.golden_import import Draft, DraftLine, GoldenImportError, write_draft
from smriti_worker.asr import SAMPLE_RATE, AsrResult, AsrSegment
from smriti_worker.diarization import SpeakerTurn


def settings(**kw: Any) -> Settings:  # noqa: ANN401
    base: dict[str, Any] = {"postgres_password": "x", "jwt_secret": "x" * 40}
    return Settings(**{**base, **kw})  # type: ignore[arg-type]


def make_call(root: Path, name: str, seconds: float = 12.0, source: str = "sahayak_call") -> Path:
    sample = root / name
    (sample / "audio").mkdir(parents=True)
    t = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
    with wave.open(str(sample / "audio" / "call.wav"), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes((6000 * np.sin(2 * np.pi * 180 * t)).astype(np.int16).tobytes())
    meta = {
        "id": name,
        "source": source,
        "meeting_type": "phone",
        "reference_status": "to_correct",
        "tracks": [{"source": "call", "audio": "audio/call.wav", "sha256": "x"}],
        "drafts": [],
    }
    (sample / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return sample


class FakeDiarizer:
    model_name = "fake-diarizer"

    def __init__(self, turns: list[SpeakerTurn]) -> None:
        self.turns = turns

    def diarize(self, audio: BinaryIO) -> list[SpeakerTurn]:
        return self.turns


class FakeTranscriber:
    provider = "tara"
    model_name = "tara:fake"

    def __init__(self) -> None:
        self.calls = 0

    def transcribe(self, audio: BinaryIO) -> AsrResult:
        self.calls += 1
        with wave.open(audio, "rb") as w:
            ms = w.getnframes() * 1000 // w.getframerate()
        seg = AsrSegment(0, ms, f"बात {self.calls}", "hi", None, None)
        return AsrResult("hi", None, ms, [seg])


TURNS = [SpeakerTurn(0, 5000, 0), SpeakerTurn(5500, 11000, 1)]


def test_both_variants_become_on_prem_drafts_and_a_rerun_resumes(tmp_path: Path) -> None:
    call = make_call(tmp_path, "sahayak-call-1")
    s = settings()
    stats = candidates.draft_call(call, FakeTranscriber(), FakeDiarizer(TURNS), s, host="box")
    assert stats is not None and stats.audio_s == pytest.approx(12.0)
    assert set(stats.asr_s) == {"pieces", "turns"}
    meta = json.loads((call / "meta.json").read_text())
    names = {d["name"]: d for d in meta["drafts"]}
    assert set(names) == {"tara_mixedcode_pieces", "tara_mixedcode_turns"}
    assert all(d["on_prem"] is True for d in names.values())
    turns = json.loads((call / "drafts" / "tara_mixedcode_turns.json").read_text())
    # One decode per turn, each line labelled with its turn's speaker.
    assert [ln["speaker"] for ln in turns["lines"]] == ["Speaker 1", "Speaker 2"]
    assert turns["lines"][0]["start_ms"] == 0 and turns["lines"][1]["start_ms"] == 5300
    assert "on-prem" in turns["produced"] and "did not leave" in turns["notes"]
    pieces = json.loads((call / "drafts" / "tara_mixedcode_pieces.json").read_text())
    assert len(pieces["lines"]) == 1 and pieces["lines"][0]["speaker"] == "Speaker 2"
    assert candidates.draft_call(call, FakeTranscriber(), FakeDiarizer(TURNS), s) is None


def test_cloud_recognizers_never_draft_golden_audio(tmp_path: Path) -> None:
    call = make_call(tmp_path, "sahayak-call-2")
    cloud = FakeTranscriber()
    cloud.is_cloud = True  # type: ignore[attr-defined]
    with pytest.raises(GoldenImportError):
        candidates.draft_call(call, cloud, FakeDiarizer(TURNS), settings())
    assert not (call / "drafts").exists()


def test_draft_names_carry_the_output_mode() -> None:
    s = settings()
    assert candidates.draft_name("indic_transcribe_core", "turns", s) == (
        "indic_transcribe_core_native_turns"
    )
    assert candidates.draft_name("indic_transcribe_flex", "pieces", s) == (
        "indic_transcribe_flex_mixed_pieces"
    )


def test_only_sahayak_calls_unless_named(tmp_path: Path) -> None:
    make_call(tmp_path, "sahayak-call-1")
    make_call(tmp_path, "meeting-clip", source="smriti_meeting")
    assert [p.name for p in candidates.call_dirs(root=tmp_path)] == ["sahayak-call-1"]
    assert [p.name for p in candidates.call_dirs(["meeting-clip"], tmp_path)] == ["meeting-clip"]
    with pytest.raises(GoldenImportError):
        candidates.call_dirs(["nope"], tmp_path)


def _sarvam(call: Path, lines: list[DraftLine]) -> None:
    write_draft(call, Draft("sarvam", "sarvam", "saaras", False, "x", "", lines))


def test_diarizer_comparison_reports_agreement(tmp_path: Path) -> None:
    call = make_call(tmp_path, "sahayak-call-3")
    _sarvam(
        call,
        [
            DraftLine("call", 0, 5000, "SPEAKER_1", "a"),
            DraftLine("call", 5500, 11000, "SPEAKER_2", "b"),
        ],
    )
    same = candidates.compare_call(call, FakeDiarizer(TURNS), FakeDiarizer(TURNS))
    track = same["tracks"][0]
    assert track["der_tiron_vs_sherpa"] == 0
    assert track["der_vs_sarvam_labels"] == {"sherpa_onnx": 0, "tiron": 0}
    assert track["speakers"] == {"sherpa_onnx": 2, "tiron": 2} and track["sarvam_speakers"] == 2
    one = candidates.compare_call(
        call, FakeDiarizer(TURNS), FakeDiarizer([SpeakerTurn(0, 11000, 0)])
    )
    assert one["tracks"][0]["der_tiron_vs_sherpa"] > 0.3
    assert one["tracks"][0]["turns"]["tiron"] == [[0, 11000, 0]]  # times only, no text


def test_coverage_counts_words_lines_and_speech_seconds(tmp_path: Path) -> None:
    call = make_call(tmp_path, "sahayak-call-4")
    _sarvam(
        call,
        [DraftLine("call", 0, 4000, "A", "एक दो तीन"), DraftLine("call", 3000, 6000, "B", "four")],
    )
    write_draft(
        call,
        Draft(
            "tara_mixedcode_turns",
            "tara",
            "t",
            True,
            "x",
            "",
            [DraftLine("call", 0, 1500, "A", "hello")],
        ),
    )
    result = draft_coverage.coverage([call])
    assert result["label"] == "coverage, not accuracy"
    assert result["calls"]["sahayak-call-4"]["sarvam"] == {"lines": 2, "words": 4, "speech_s": 6.0}
    assert result["totals"]["tara_mixedcode_turns"] == {
        "calls": 1,
        "lines": 1,
        "words": 1,
        "speech_s": 1.5,
    }
    table = draft_coverage.format_tables(result)
    assert "coverage, not accuracy" in table and "4 / 2 / 6" in table
    assert "एक" not in table  # counts only, never the text


# --- shrinking and IndicConformer (4.13) --------------------------------------------


def test_shrunk_drafts_get_a_suffix_and_never_replace_the_float32_ones() -> None:
    assert candidates.draft_name("indic_transcribe_core", "pieces", settings()) == (
        "indic_transcribe_core_native_pieces"
    )
    bf16 = settings(candidate_dtype="bfloat16")
    assert candidates.draft_name("indic_transcribe_flex", "turns", bf16) == (
        "indic_transcribe_flex_mixed_turns_bf16"
    )
    int8 = settings(candidate_quantization="int8_dynamic")
    assert candidates.draft_name("indic_transcribe_core", "turns", int8).endswith("_turns_int8")
    onnx = settings(candidate_quantization="onnx_int8_encoder")
    assert candidates.draft_name("indic_transcribe_core", "pieces", onnx).endswith("_onnx_int8")
    ff = settings(candidate_quantization="int8_encoder_ff")
    assert candidates.draft_name("indic_transcribe_core", "pieces", ff).endswith("_pieces_ff_int8")
    # IndicConformer runs its shipped ONNX graphs: named by decoder, never suffixed.
    assert candidates.draft_name("indic_conformer", "pieces", onnx) == "indic_conformer_rnnt_pieces"
    ctc = settings(indic_conformer_decoder="ctc")
    assert candidates.draft_name("indic_conformer", "turns", ctc) == "indic_conformer_ctc_turns"


def test_the_float32_draft_of_each_shrunk_one() -> None:
    from smriti_eval.__main__ import shrunk_base

    assert shrunk_base("indic_transcribe_core_native_pieces_onnx_int8") == (
        "indic_transcribe_core_native_pieces"
    )
    assert shrunk_base("indic_transcribe_core_native_pieces_int8") == (
        "indic_transcribe_core_native_pieces"
    )
    assert (
        shrunk_base("indic_transcribe_flex_mixed_turns_bf16") == "indic_transcribe_flex_mixed_turns"
    )
    assert shrunk_base("indic_transcribe_core_native_turns_ff_int8") == (
        "indic_transcribe_core_native_turns"
    )
    assert shrunk_base("sarvam") is None


def _write(call: Path, name: str, texts: list[str]) -> None:
    lines = [
        DraftLine("call", i * 1000, i * 1000 + 900, "Speaker 1", t) for i, t in enumerate(texts)
    ]
    write_draft(call, Draft(name, "p", "m", True, "today", "", lines))


def test_agreement_is_wer_against_the_float32_draft(tmp_path: Path) -> None:
    one, two = make_call(tmp_path, "sahayak-call-1"), make_call(tmp_path, "sahayak-call-2")
    _write(one, "x_pieces", ["हाँ जी मैडम", "मेल नहीं आया"])
    _write(one, "x_pieces_int8", ["हाँ जी मैडम", "मेल नहीं आया"])
    _write(two, "x_pieces", ["one two three four"])
    _write(two, "x_pieces_int8", ["one two tree four"])
    result = candidates.agreement([one, two], "x_pieces", "x_pieces_int8")
    assert result["calls"] == 2 and result["identical_calls"] == 1
    assert result["wer_basic"] == pytest.approx(1 / 10, abs=1e-4)  # 1 error in 10 words
    assert "not accuracy" in result["note"]
    assert [r["identical"] for r in result["rows"]] == [True, False]
    assert result["repeats_base"] == 0 and result["words_other"] == 10


def test_agreement_counts_repetition_loops(tmp_path: Path) -> None:
    one = make_call(tmp_path, "sahayak-call-1")
    _write(one, "x_pieces", ["मेल नहीं आया"])
    _write(one, "x_pieces_ff_int8", ["मेल मेल मेल नहीं आया"])
    result = candidates.agreement([one], "x_pieces", "x_pieces_ff_int8")
    assert (result["repeats_base"], result["repeats_other"]) == (0, 2)
    assert (result["words_base"], result["words_other"]) == (3, 5)


def test_timing_only_runs_every_variant_and_writes_nothing(tmp_path: Path) -> None:
    call = make_call(tmp_path, "sahayak-call-1")
    s = settings()
    candidates.draft_call(call, FakeTranscriber(), FakeDiarizer(TURNS), s)
    before = sorted(p.name for p in (call / "drafts").iterdir())
    stats = candidates.draft_call(call, FakeTranscriber(), FakeDiarizer(TURNS), s, write=False)
    assert stats is not None and set(stats.asr_s) == {"pieces", "turns"}
    assert sorted(p.name for p in (call / "drafts").iterdir()) == before


def test_the_sequential_pipeline_unloads_the_diarizer_before_loading_the_recognizer(
    tmp_path: Path,
) -> None:
    calls = [make_call(tmp_path, "sahayak-call-1"), make_call(tmp_path, "sahayak-call-2")]
    order: list[str] = []

    def diarizer() -> FakeDiarizer:
        order.append("diarizer")
        return FakeDiarizer(TURNS)

    def transcriber() -> FakeTranscriber:
        order.append("recognizer")
        return FakeTranscriber()

    result = candidates.sequential_memory(calls, diarizer, transcriber, settings())
    assert order == ["diarizer", "recognizer"]
    assert result["calls"] == 2 and result["audio_s"] == pytest.approx(24.0)
    assert result["pipeline_peak_mb"] >= result["peak_after_diarize_mb"] > 0


def test_int8_dynamic_quantizes_every_linear_layer() -> None:
    torch = pytest.importorskip("torch")
    from smriti_worker.candidates.indic import quantize_linear_int8

    model = torch.nn.Sequential(torch.nn.Linear(8, 8), torch.nn.ReLU(), torch.nn.Linear(8, 2))
    quantize_linear_int8(model, "float32")
    assert all("quantized" in type(m).__module__ for m in (model[0], model[2]))
    with pytest.raises(ValueError):
        quantize_linear_int8(torch.nn.Linear(2, 2), "bfloat16")


def test_encoder_ff_int8_quantizes_only_the_encoders_feed_forward_layers() -> None:
    torch = pytest.importorskip("torch")
    from smriti_worker.candidates.indic import quantize_encoder_ff_int8

    class FF(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.linear1, self.linear2 = torch.nn.Linear(8, 16), torch.nn.Linear(16, 8)

    class Layer(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.feed_forward1, self.feed_forward2 = FF(), FF()
            self.linear_q = torch.nn.Linear(8, 8)  # attention

    model = torch.nn.Module()
    model.encoder = torch.nn.Module()
    model.encoder.layers = torch.nn.ModuleList([Layer()])
    model.decoder = torch.nn.Module()
    model.decoder.feed_forward = FF()  # never touched, whatever its name
    assert quantize_encoder_ff_int8(model) == 4
    layer = model.encoder.layers[0]
    assert "quantized" in type(layer.feed_forward1.linear1).__module__
    assert "quantized" in type(layer.feed_forward2.linear2).__module__
    assert type(layer.linear_q) is torch.nn.Linear
    assert type(model.decoder.feed_forward.linear1) is torch.nn.Linear
    with pytest.raises(ValueError):
        quantize_encoder_ff_int8(torch.nn.Sequential(torch.nn.Linear(2, 2)))

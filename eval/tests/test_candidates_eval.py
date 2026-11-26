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

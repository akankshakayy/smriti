"""eval/golden/CONVENTIONS.md as the scorer applies it: number words to digits on
both sides, and [unclear] spans (with the hypothesis words aligned to them) left
out of WER and counted. Synthetic text only."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

import pytest

from smriti_backend.settings import Settings
from smriti_eval import asr_eval, metrics
from smriti_eval.golden import load_all, sha256_of
from smriti_eval.normalize import UNCLEAR, basic, words
from smriti_eval.numbers import fold_numbers
from smriti_worker.asr import AsrResult, AsrSegment
from smriti_worker.diarization import SpeakerTurn


def fold(text: str) -> str:
    return " ".join(fold_numbers(basic(text).split()))


# --- numbers


@pytest.mark.parametrize("said", ["तीन SBY", "teen SBY", "three SBY", "3 SBY", "३ SBY"])
def test_number_words_in_every_script_become_digits(said: str) -> None:
    assert fold(said) == "3 sby"


@pytest.mark.parametrize(
    ("said", "digits"),
    [
        ("दो सौ पाँच रुपये", "205 रुपये"),
        ("two hundred five", "205"),
        ("do sau paanch", "205"),
        ("twenty five accounts", "25 accounts"),
        ("पच्चीस हज़ार", "25000"),
        ("एक लाख पचास हजार", "150000"),
        ("1 crore 20 lakh", "12000000"),
        ("2 lakh", "200000"),
        ("2,50,000 and 2,500", "250000 and 2500"),
        ("निन्यानवे", "99"),
        ("छः", "6"),
    ],
)
def test_a_run_of_number_words_is_one_number(said: str, digits: str) -> None:
    assert " ".join(words(said, "basic")) == digits


def test_neighbouring_numbers_stay_separate() -> None:
    assert fold("दो तीन दिन") == "2 3 दिन"  # two or three days, not 5
    assert fold("1 2 3") == "1 2 3"


def test_everyday_words_are_not_numbers() -> None:
    assert fold("do it so we sat saath") == "do it so we sat saath"
    assert fold("do lakh") == "200000"
    assert fold("साथ साठ") == "साथ 60"
    assert fold("डेढ़ लाख") == "डेढ 100000"  # fractions stay as said


def test_numbers_match_across_scripts_at_every_level() -> None:
    for level in ("romanized", "basic", "script_equivalent"):
        assert metrics.wer("3 SBY account", "तीन SBY account", level).errors == 0
    # Digits are not phonetic-keyed: 100 and 1000 stay different.
    assert metrics.wer("100", "1000").errors == 1


# --- [unclear]


def test_unclear_becomes_one_marker() -> None:
    assert words("CSP ne [unclear] bola") == [*words("CSP ne"), UNCLEAR, *words("bola")]
    assert words("[Unclear] [ unclear ]") == [UNCLEAR]  # adjacent spans merge


def test_unclear_takes_the_hypothesis_words_aligned_to_it() -> None:
    ref = words("CSP ne [unclear] bola")
    hyp = words("CSP ne kuch aur bola")
    alignment = metrics.align(ref, hyp)
    assert (alignment.errors, alignment.unclear_spans, alignment.excluded) == (0, 1, 2)
    assert alignment.kept == [0, 1, 4]
    assert metrics.wer("CSP ne [unclear] bola", "CSP ne kuch aur bola").reference_length == 3


def test_unclear_never_hides_errors_outside_its_span() -> None:
    alignment = metrics.align(words("[unclear] account khula"), words("x account band"))
    assert alignment.errors == 1  # band/khula still counts
    assert alignment.excluded == 1
    assert sum(alignment.charged) == alignment.errors


def test_unclear_absorbs_nothing_when_nothing_was_heard_there() -> None:
    alignment = metrics.align(words("ok [unclear] ji"), words("ok ji"))
    assert (alignment.errors, alignment.excluded) == (0, 0)


def test_unclear_prefers_matching_words_over_taking_them() -> None:
    alignment = metrics.align(words("hello [unclear] sir"), words("hello sir"))
    assert alignment.kept == [0, 1] and alignment.excluded == 0


def test_cer_leaves_out_the_same_words() -> None:
    assert metrics.cer("ok [unclear] ji", "ok blah blah ji").errors == 0


def test_cp_wer_does_not_count_unclear_as_a_reference_word() -> None:
    ref = {"A": words("hello [unclear]"), "B": words("ji")}
    hyp = {"0": words("hello mumble"), "1": words("ji")}
    assert metrics.cp_wer(ref, hyp) == metrics.ErrorRate(0, 2)


# --- the whole scorer


class Transcriber:
    model_name = "fake-asr:test"

    def transcribe(self, audio: BinaryIO) -> AsrResult:
        return AsrResult(
            "hi", 1.0, 6_000,
            [AsrSegment(0, 6_000, "तीन SBY account हम्म कुछ सुना खुले", "hi", -0.2, 0.01)],
        )  # fmt: skip


class Diarizer:
    model_name = "fake-diarizer:test"

    def diarize(self, audio: BinaryIO) -> list[SpeakerTurn]:
        return [SpeakerTurn(0, 6_000, 0)]


def test_run_reports_excluded_words_and_scores_numbers(tmp_path: Path) -> None:
    sample = tmp_path / "golden" / "call"
    (sample / "audio").mkdir(parents=True)
    (sample / "audio" / "call.wav").write_bytes(b"audio")
    meta = {
        "id": "call", "language": "hinglish", "reference_status": "verified",
        "meeting_type": "phone",
        "tracks": [{"source": "call", "audio": "audio/call.wav",
                    "sha256": sha256_of(sample / "audio" / "call.wav")}],
    }  # fmt: skip
    (sample / "meta.json").write_text(json.dumps(meta))
    (sample / "reference_transcript.txt").write_text(
        "[call 0:00.00-0:06.00] 3 SBY account [unclear] खुले\n", encoding="utf-8"
    )
    result, _ = asr_eval.run(
        load_all(tmp_path / "golden"),
        Transcriber(),
        Diarizer(),
        Settings(),
        results_dir=tmp_path / "results",
        now=lambda: datetime(2026, 11, 25, tzinfo=UTC),
    )
    totals = result["totals"]
    assert totals["reference_words"] == 4  # 3, SBY, account, खुले
    assert totals["wer"] == 0
    assert (totals["unclear_spans"], totals["unclear_excluded_words"]) == (1, 3)
    assert "3 hypothesis word(s)" in asr_eval.format_unclear(totals)

"""Script-equivalent WER, cpWER, per-word attribution and the category breakdown
(language, meeting type, overlap, short turns), on synthetic Hinglish."""

import json
from pathlib import Path

import pytest

from smriti_backend.transliteration import DictionaryError, english_in_devanagari, parse
from smriti_eval import asr_eval, metrics
from smriti_eval.golden import load_sample, sha256_of
from smriti_eval.normalize import words
from smriti_worker.asr import AsrResult, AsrSegment, AsrWord
from smriti_worker.diarization import SpeakerTurn

# --- script-equivalent normalization ---


def test_english_written_in_devanagari_counts_as_the_english_word() -> None:
    ref = "Sunday को call पर meeting है"
    hyp = "संडे को कॉल पर मीटिंग है"

    assert metrics.wer(ref, hyp, "script_equivalent").errors == 0
    assert metrics.wer(ref, hyp, "basic").errors == 3


def test_hindi_in_roman_script_still_counts_as_an_error() -> None:
    # Strict on purpose: only English words in Devanagari are forgiven.
    assert metrics.wer("ठीक है", "theek hai", "script_equivalent").errors == 2
    assert metrics.wer("ठीक है", "theek hai", "romanized").errors == 0


def test_the_dictionary_never_maps_hindi_words() -> None:
    mapping = english_in_devanagari()
    for hindi in ("काल", "कल", "सारी", "बस", "हाय", "है", "नहीं", "को"):
        assert hindi not in mapping
    assert all(english.isascii() and english.isalpha() for english in mapping.values())


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("call\tकॉल\ncool\tकॉल\n", "both"),
        ("Ravi 2\tरवि\n", "not one English word"),
        ("call\tcall\n", "bad spelling"),
    ],
)
def test_ambiguous_or_malformed_dictionary_lines_are_refused(text: str, message: str) -> None:
    with pytest.raises(DictionaryError, match=message):
        parse(text)


# --- per-word attribution and cpWER ---


def test_errors_are_charged_to_reference_words_and_sum_to_the_distance() -> None:
    ref = ["a", "b", "c", "d"]
    hyp = ["x", "a", "c", "d", "e"]  # insert x, delete b, insert e

    charged = metrics.errors_per_reference_word(ref, hyp)

    assert sum(charged) == metrics.edit_distance(ref, hyp) == 3
    assert charged[3] == 1  # the trailing insertion goes to the word before it


def test_cpwer_equals_wer_when_every_word_goes_to_the_right_speaker() -> None:
    ref = {"A": ["aaj", "report", "bhejo"], "B": ["theek", "hai"]}
    hyp = {"1": ["theek", "hai"], "0": ["aaj", "report", "bhejo"]}  # labels differ

    assert metrics.cp_wer(ref, hyp).errors == 0


def test_cpwer_counts_words_given_to_the_wrong_speaker() -> None:
    ref = {"A": ["aaj", "report", "bhejo"], "B": ["theek", "hai"]}
    hyp = {"0": ["aaj", "report", "bhejo", "theek"], "1": ["hai"]}

    result = metrics.cp_wer(ref, hyp)

    assert result.errors == 2  # "theek" inserted for A, deleted for B
    assert result.reference_length == 5


def test_cpwer_counts_a_missing_or_extra_speaker() -> None:
    ref = {"A": ["haan"], "B": ["nahi", "abhi"]}

    assert metrics.cp_wer(ref, {"0": ["haan"]}).errors == 2  # all of B deleted
    assert metrics.cp_wer({"A": ["haan"]}, {"0": ["haan"], "1": ["hmm"]}).errors == 1


# --- the breakdown on a sample ---


def make_sample(root: Path, meeting_type: str = "in_room") -> Path:
    path = root / "s"
    (path / "audio").mkdir(parents=True)
    (path / "audio" / "mic.wav").write_bytes(b"x")
    (path / "meta.json").write_text(
        json.dumps(
            {
                "id": "s",
                "language": "hinglish",
                "meeting_type": meeting_type,
                "reference_status": "verified",
                "tracks": [
                    {
                        "source": "mic",
                        "audio": "audio/mic.wav",
                        "sha256": sha256_of(path / "audio" / "mic.wav"),
                    }
                ],
            }
        )
    )
    # Asha 0-5 s; Ravi answers "haan" at 4.5-5.5 s (short, over Asha); Ravi 6-10 s.
    (path / "reference_transcript.txt").write_text(
        "[mic 0-5] Monday ko report bhejna hai\n"
        "[mic 4.5-5.5] haan\n"
        "[mic 6-10] main call pe confirm karunga\n",
        encoding="utf-8",
    )
    (path / "reference_turns.tsv").write_text(
        "mic\t0\t5\tAsha\nmic\t4.5\t5.5\tRavi\nmic\t6\t10\tRavi\n"
    )
    return path


def word_segment(start_s: float, text: str) -> AsrSegment:
    tokens = text.split()
    words_ = [
        AsrWord(round((start_s + 0.4 * i) * 1000), round((start_s + 0.4 * i + 0.3) * 1000), w, 0.9)
        for i, w in enumerate(tokens)
    ]
    return AsrSegment(words_[0].start_ms, words_[-1].end_ms, text, None, -0.2, 0.01, words_)


def score(path: Path, segments: list[AsrSegment], turns: list[SpeakerTurn]) -> dict:  # type: ignore[type-arg]
    sample = load_sample(path)
    totals, _ = asr_eval.score_track(
        sample, "mic", AsrResult("hi", 0.9, 10_000, segments), turns, 1.0, 1.0
    )
    return totals.summary()


def test_breakdown_by_overlap_short_turns_language_and_meeting_type(tmp_path: Path) -> None:
    path = make_sample(tmp_path)
    # The overlapped "haan" is missed; Monday is written in Devanagari.
    segments = [
        word_segment(0, "मंडे ko report bhejna hai"),
        word_segment(6, "main call pe confirm karunga"),
    ]
    turns = [SpeakerTurn(0, 5_000, 0), SpeakerTurn(5_500, 10_000, 1)]

    summary = score(path, segments, turns)
    b = summary["breakdown"]

    assert summary["reference_words"] == 11
    assert summary["wer_script_equivalent"] == pytest.approx(1 / 11, abs=1e-4)  # haan missed
    assert summary["wer_basic"] == pytest.approx(2 / 11, abs=1e-4)  # + मंडे
    # Both lines 1 and 2 overlap each other (Asha 0-5, Ravi 4.5-5.5).
    assert b["overlap"]["reference_words"] == 6
    assert b["no_overlap"]["wer_script_equivalent"] == 0
    assert b["short_turn"]["reference_words"] == 1
    assert b["short_turn"]["wer_script_equivalent"] == 1.0
    assert b["long_turn"]["wer_script_equivalent"] == 0
    assert b["language:hinglish"]["reference_words"] == 11
    assert b["meeting_type:in_room"]["reference_words"] == 11
    assert summary["cpwer_script_equivalent"] == pytest.approx(1 / 11, abs=1e-4)
    assert b["source:smriti_meeting"]["reference_words"] == 11


def test_languages_without_verified_words_read_not_measured(tmp_path: Path) -> None:
    summary = score(make_sample(tmp_path), [word_segment(0, "Monday ko report")], [])
    b = summary["breakdown"]
    # No Bengali sample yet: shown as not measured, never as 0% or left out.
    for language in ("bn", "en", "hi"):
        assert b[f"language:{language}"] == {"status": "not measured", "reference_words": 0}
    assert "wer" in b["language:hinglish"]
    table = asr_eval.format_breakdown(summary)
    assert any(r.startswith("language:bn") and "not measured" in r for r in table.splitlines())


def test_cpwer_rises_when_diarization_gives_words_to_the_wrong_speaker(tmp_path: Path) -> None:
    path = make_sample(tmp_path, meeting_type="online")
    segments = [word_segment(0, "Monday ko report bhejna hai"), word_segment(4.6, "haan"),
                word_segment(6, "main call pe confirm karunga")]  # fmt: skip
    one_voice = [SpeakerTurn(0, 10_000, 0)]

    summary = score(path, segments, one_voice)

    assert summary["wer_script_equivalent"] == 0
    # The one voice maps to Ravi (6 words): Asha's 5 are insertions there and
    # deletions for her.
    assert summary["cpwer_script_equivalent"] == pytest.approx(10 / 11, abs=1e-4)
    assert "meeting_type:online" in summary["breakdown"]


def test_levels_are_listed_once() -> None:
    assert asr_eval.LEVELS == ("romanized", "basic", "script_equivalent")
    assert words("मीटिंग", "script_equivalent") == ["meeting"]


def test_the_normalized_version_is_scored_next_to_the_raw_one(tmp_path: Path) -> None:
    from smriti_backend.transcript_normalize import default_normalizer
    from smriti_eval.normalized import derived

    path = make_sample(tmp_path)
    segments = [word_segment(0, "मंडे ko report bhejna hai"), word_segment(4.6, "haan"),
                word_segment(6, "main कॉल pe confirm karunga")]  # fmt: skip
    sample = load_sample(path)
    asr = AsrResult("hi", 0.9, 10_000, segments)
    turns = [SpeakerTurn(0, 5_000, 0), SpeakerTurn(4_500, 5_500, 1), SpeakerTurn(6_000, 10_000, 1)]

    raw, _ = asr_eval.score_track(sample, "mic", asr, turns, 1.0, 1.0)
    norm, _ = asr_eval.score_track(
        sample, "mic", derived(default_normalizer())(asr), turns, 1.0, 1.0
    )

    assert raw.summary()["wer_basic"] == pytest.approx(2 / 11, abs=1e-4)
    assert norm.summary()["wer_basic"] == 0
    assert norm.summary()["wer_script_equivalent"] == raw.summary()["wer_script_equivalent"] == 0

"""Metrics on cases small enough to check by hand."""

import pytest

from smriti_eval import metrics


def test_edit_distance() -> None:
    assert metrics.edit_distance("kitten", "sitting") == 3
    assert metrics.edit_distance([], ["a"]) == 1
    assert metrics.edit_distance(["a", "b"], ["a", "b"]) == 0


def test_wer_counts_substitutions_deletions_insertions() -> None:
    result = metrics.wer("the launch is on friday", "the lunch is friday now", "basic")
    # lunch (sub), on (del), now (ins)
    assert (result.errors, result.reference_length) == (3, 5)
    assert result.rate == pytest.approx(0.6)


def test_wer_ignores_script_and_punctuation_at_the_romanized_level() -> None:
    reference = "मीटिंग ठीक है, Google पे"
    hypothesis = "meeting theek hai google pe"
    assert metrics.wer(reference, hypothesis).errors == 0
    assert metrics.wer(reference, hypothesis, "basic").errors == 4  # the 4 Devanagari words


def test_romanized_level_is_deliberately_lossy() -> None:
    # The price of matching spellings across scripts: close words can share a key.
    assert metrics.wer("launch", "lunch").errors == 0
    assert metrics.wer("launch", "lunch", "basic").errors == 1


def test_cer_and_empty_reference() -> None:
    assert metrics.cer("abc", "abd").errors == 1
    assert metrics.wer("", "anything").rate is None


def test_missed_speech_is_reference_time_without_any_asr_segment() -> None:
    reference = [(0, 10_000), (20_000, 30_000)]
    hypothesis = [(0, 4_000), (2_000, 6_000), (25_000, 40_000)]
    # 0-6 s covered, 6-10 s missed; 20-25 s missed, 25-30 s covered.
    assert metrics.missed_ms(reference, hypothesis) == 9_000
    assert metrics.total_ms(reference) == 20_000


def test_der_is_zero_when_labels_differ_but_turns_match() -> None:
    reference = [(0, 5_000, "Asha"), (5_000, 10_000, "Ravi")]
    hypothesis = [(0, 5_000, "1"), (5_000, 10_000, "0")]
    result = metrics.der(reference, hypothesis)
    assert result.rate == 0
    assert result.reference_ms == 10_000


def test_der_counts_missed_false_alarm_and_confusion() -> None:
    reference = [(0, 4_000, "A"), (4_000, 8_000, "B")]
    hypothesis = [
        (0, 3_000, "x"),  # A, 1 s of A missed
        (4_000, 6_000, "x"),  # B labelled as A's voice: confusion
        (6_000, 8_000, "y"),  # B
        (8_000, 9_000, "y"),  # nobody speaks: false alarm
    ]
    result = metrics.der(reference, hypothesis)
    assert (result.missed_ms, result.false_alarm_ms, result.confusion_ms) == (1_000, 1_000, 2_000)
    assert result.rate == pytest.approx(4_000 / 8_000)


def test_der_with_many_speakers_uses_the_greedy_mapping() -> None:
    reference = [(i * 1_000, (i + 1) * 1_000, f"r{i}") for i in range(9)]
    hypothesis = [(i * 1_000, (i + 1) * 1_000, f"h{i}") for i in range(9)]
    assert metrics.der(reference, hypothesis).rate == 0

"""The enhancement trial's measures (plan 10.21), synthetic text: words captured,
repetitions (a model looping), agreement across scripts."""

from smriti_worker.enhance import agreement, repetition_share, summary, words


def test_words_are_counted_in_either_script() -> None:
    assert len(words("मीटिंग kal hai")) == 3
    assert words("Kal HAI") == words("kal hai")


def test_repetitions_find_a_looping_model() -> None:
    assert repetition_share("one two three four five six") == 0.0
    assert repetition_share("ok go now ok go now ok go now") == 1.0


def test_agreement_is_one_minus_word_error_rate() -> None:
    assert agreement("a b c d", "a b c d") == 1.0
    assert agreement("a b c d", "a b x d") == 0.75
    assert agreement("", "anything") is None
    assert summary("a b c", "a b c d") == {"words": 3, "repetition_share": 0.0, "agreement": 0.75}

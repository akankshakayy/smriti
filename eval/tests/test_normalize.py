"""Devanagari / Roman normalization: the same spoken word scores as a match in
either script, and the cleanup does not merge words that differ."""

import pytest

from smriti_eval.normalize import basic, romanize_word, romanized, words


def test_basic_strips_case_punctuation_and_variant_marks() -> None:
    # danda, comma, nukta (ज़ -> ज), chandrabindu (हँ -> हं), Devanagari digits
    assert basic("Hello, SEO। ज़रूर हँसी ॥ ३ बजे!") == "hello seo जरूर हंसी 3 बजे"


def test_romanization_drops_the_word_final_schwa() -> None:
    assert romanize_word("कमल") == "kamal"
    assert romanize_word("नहीं") == "nahiin"
    assert romanize_word("क्या") == "kyaa"


@pytest.mark.parametrize(
    ("devanagari", "roman"),
    [
        ("मीटिंग", "meeting"),
        ("ठीक है", "theek hai"),
        ("करना", "karna"),
        ("गूगल", "Google"),
        ("जावास्क्रिप्ट", "JavaScript"),
        ("वेबसाइट", "website"),
        ("नहीं", "nahi"),
        ("मैं", "main"),
        ("ज़रूर", "zaroor"),
        ("बहुत", "bahut"),
    ],
)
def test_the_same_word_matches_across_scripts(devanagari: str, roman: str) -> None:
    assert romanized(devanagari) == romanized(roman)


@pytest.mark.parametrize(("a", "b"), [("कल", "काम"), ("page", "website"), ("हाँ", "नहीं")])
def test_different_words_stay_different(a: str, b: str) -> None:
    assert romanized(a) != romanized(b)


def test_basic_level_still_counts_script_differences() -> None:
    assert words("मीटिंग", "basic") != words("meeting", "basic")
    with pytest.raises(ValueError):
        words("x", "fancy")

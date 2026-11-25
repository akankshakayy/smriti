"""Glossary + script normalization without an LLM: what it changes, and that it
never touches numbers or names outside the glossary. Synthetic text only."""

from smriti_backend.transcript_normalize import GlossaryEntry, default_normalizer

GLOSSARY = [
    GlossaryEntry("AePS", ("एईपीएस", "a e p s")),
    GlossaryEntry("circle head", ("सर्कल हेड",)),
    GlossaryEntry("Ashutosh", ("आशुतोष",)),
]


def test_english_words_in_devanagari_go_to_roman_script() -> None:
    text, changes = default_normalizer().normalize("मंडे को कॉल पर मीटिंग है")

    assert text == "monday को call पर meeting है"
    assert [c.rule for c in changes] == ["script", "script", "script"]


def test_glossary_spellings_become_the_term_across_scripts_and_words() -> None:
    normalizer = default_normalizer(GLOSSARY)

    text, changes = normalizer.normalize("एईपीएस का काम सर्कल हेड, आशुतोष देखेंगे")

    assert text == "AePS का काम circle head, Ashutosh देखेंगे"
    assert {c.rule for c in changes} == {"glossary"}


def test_junk_marks_and_replacement_characters_are_removed() -> None:
    text, changes = default_normalizer().normalize("ौहम कल � बात करेंगे")

    assert text == "हम कल बात करेंगे"
    assert [c.rule for c in changes] == ["junk", "junk"]


def test_numbers_are_never_changed() -> None:
    normalizer = default_normalizer([GlossaryEntry("five", ("5",)), GlossaryEntry("CSP 2", ())])

    text, changes = normalizer.normalize("5 बजे ₹5000 और 98765 43210 पर कॉल")

    assert text == "5 बजे ₹5000 और 98765 43210 पर call"
    assert [c.rule for c in changes] == ["script"]


def test_names_outside_the_glossary_are_never_changed() -> None:
    # A misheard name (आशोतोर) is not a listed spelling and its key differs: left alone.
    text, changes = default_normalizer(GLOSSARY).normalize("आशोतोर और रवि ने बोला")

    assert text == "आशोतोर और रवि ने बोला"
    assert changes == []


def test_short_glossary_keys_only_match_exactly() -> None:
    normalizer = default_normalizer([GlossaryEntry("DC", ("डीसी",))])

    assert normalizer.normalize("डीसी आए")[0] == "DC आए"
    assert normalizer.normalize("दिसी आए")[0] == "दिसी आए"  # same short key, not listed


def test_a_comma_inside_a_multiword_run_blocks_the_match() -> None:
    text, changes = default_normalizer(GLOSSARY).normalize("सर्कल, हेड")

    # Not the glossary term; हेड alone is still a dictionary word.
    assert text == "सर्कल, head"
    assert [c.rule for c in changes] == ["script"]

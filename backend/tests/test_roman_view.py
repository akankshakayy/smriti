"""The Roman view's word choices (plan 10.29). Synthetic sentences only."""

from smriti_backend.scripts_view.romanize import (
    Glossary,
    Stats,
    choose,
    devanagari_words,
    english_words,
    hindi_common,
    romanize_text,
)
from smriti_backend.textnorm import basic

GLOSSARY = Glossary.of([("Paytm", ["पेटीएम"]), ("Rakesh", [])])


def test_lists_load_and_keep_hindi_function_words_out_of_english() -> None:
    assert {"meeting", "account", "loan"} <= english_words()
    assert {basic(w) for w in ("और", "जब", "दो", "इन", "बस", "में")} <= hindi_common()


def test_glossary_then_dictionary_then_english_then_hindi() -> None:
    assert choose(basic("पेटीएम"), ["paytiem"], GLOSSARY) == ("Paytm", "glossary")
    assert choose(basic("राकेश"), ["rakesh"], GLOSSARY) == ("Rakesh", "glossary")
    assert choose(basic("मीटिंग"), ["miting"], GLOSSARY) == ("meeting", "dictionary")
    # Not in the hand-checked list: an IndicXlit candidate that is an English word.
    assert choose(basic("स्प्रेडशीट"), ["spredsheet", "spreadsheet"], GLOSSARY) == (
        "spreadsheet",
        "english",
    )
    # A common Hindi word whose romanization is also English stays Hindi.
    assert choose(basic("और"), ["aur", "our"], GLOSSARY) == ("aur", "hindi")
    assert choose(basic("जब"), ["jab", "job"], GLOSSARY) == ("jab", "hindi")
    # No IndicXlit candidates (worker not run yet): the rule-based romanization.
    assert choose(basic("कमल"), [], GLOSSARY) == ("kamal", "hindi")


def test_a_line_keeps_everything_but_devanagari_and_counts_choices() -> None:
    text = "कल की मीटिंग में Rakesh ने [PHONE] दिया।"
    cands = {basic("कल"): ["kal"], basic("की"): ["ki"], basic("में"): ["mein"],
             basic("ने"): ["ne"], basic("दिया"): ["diya"]}  # fmt: skip
    stats = Stats()
    out = romanize_text(text, cands, GLOSSARY, stats)
    assert out == "kal ki meeting mein Rakesh ne [PHONE] diya."
    assert stats.as_dict() == {"words": 6, "glossary": 0, "dictionary": 1, "english": 0, "hindi": 5}


def test_distinct_words_for_the_transliterator() -> None:
    assert devanagari_words(["कल की बात", "कल Paytm", "123"]) == sorted(
        {basic("कल"), basic("की"), basic("बात")}
    )

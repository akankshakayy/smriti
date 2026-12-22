"""Plan 10.67: no anonymous speaker labels in summaries or action points."""

from smriti_backend.llm.prompts import get_prompt
from smriti_backend.summaries.speakers import is_anonymous, mentions_name, names_anonymous, neutral


def test_anonymous_labels_are_found_and_neutralized() -> None:
    assert names_anonymous("Speaker 2 will send the deck")
    assert names_anonymous("as speaker-3 said") and names_anonymous("स्पीकर 2 ने कहा")
    assert not names_anonymous("Rahul will send the deck") and not names_anonymous("loudspeaker")
    assert neutral("Speaker 2 will send the deck") == "A participant will send the deck"
    assert neutral("The team agreed with Speaker 1.") == "The team agreed with a participant."
    assert neutral("Rahul agreed") == "Rahul agreed"


def test_only_a_label_is_an_anonymous_owner() -> None:
    for owner in ("Speaker 2", " speaker 10 ", "Me", "unknown speaker"):
        assert is_anonymous(owner)
    for owner in (None, "", "Rahul", "Speaker 2's manager Rahul"):
        assert not is_anonymous(owner)


def test_mentions_name_matches_words_only() -> None:
    assert mentions_name("Asha will call the bank", "Asha Verma")
    assert not mentions_name("Ashanti will call", "Asha")


def test_new_prompts_forbid_anonymous_speakers() -> None:
    from smriti_backend.actions import extraction
    from smriti_backend.summaries import evaluator

    for name, version in (
        ("summary.extract", 8),
        ("summary.merge", 5),
        ("summary.evaluate", 3),
        ("actions.extract", 4),
        ("actions.verify", 3),
    ):
        system = get_prompt(name, version).messages[0][1].template
        assert "Speaker 2" in system, name
    assert extraction.EXTRACT_PROMPT == ("actions.extract", 4)
    assert extraction.VERIFY_PROMPT == ("actions.verify", 3)
    assert evaluator.EVALUATE_PROMPT == ("summary.evaluate", 3)

"""English summaries and action points (plan 10.18), synthetic lines only: the
pinned prompts ask for English whatever the transcript's language, names in English
letters, deadlines and quotes as said; an owner written in English letters is
accepted when the cited line says the name in Devanagari; the evaluator and the
verifier are told an English item may rest on Hindi evidence."""

import uuid

from smriti_backend.actions.extraction import EXTRACT_PROMPT as ACTIONS_PROMPT
from smriti_backend.actions.extraction import VERIFY_PROMPT
from smriti_backend.llm.prompts import get_prompt
from smriti_backend.summaries.evaluator import EVALUATE_PROMPT
from smriti_worker.summarize import EXTRACT_PROMPT, MERGE_PROMPT, Exchange, Line, check_items
from smriti_worker.summary_context import EXTRACT_PROMPT as CONTEXT_PROMPT


def system(name_version: tuple[str, int]) -> str:
    prompt = get_prompt(*name_version)
    return "\n".join(t.template for role, t in prompt.messages if role == "system")


def test_the_writing_prompts_ask_for_english_with_names_in_english_letters() -> None:
    for pinned in (EXTRACT_PROMPT, CONTEXT_PROMPT, MERGE_PROMPT, ACTIONS_PROMPT):
        text = system(pinned)
        assert "whatever language the transcript is in" in text, pinned
        assert "English (Latin) letters" in text, pinned
        assert "keep names, numbers and quoted words as spoken" not in text, pinned
    # Deadlines stay in the speaker's words (they are quotes).
    assert "exact words of the cited lines" in system(EXTRACT_PROMPT)
    assert "in its language and script" in system(ACTIONS_PROMPT)


def test_the_checkers_know_english_items_can_rest_on_hindi_evidence() -> None:
    for pinned in (EVALUATE_PROMPT, VERIFY_PROMPT):
        assert (
            "A faithful translation, or a name written in English letters, is not a change"
            in system(pinned)
        )


def line(ref: str, text: str, speaker: str = "Speaker 1") -> Line:
    return Line(ref, uuid.uuid4(), 0, "mic", speaker, text)


def test_an_owner_in_english_letters_matches_the_name_said_in_devanagari() -> None:
    lines = [line("S1", "प्रिया डेक भेजेगी शुक्रवार तक"), line("S2", "ठीक है")]
    items = check_items(
        {
            "commitments": [
                {
                    "text": "Priya will send the deck",
                    "owner": "Priya",
                    "due": "शुक्रवार",
                    "citations": ["S1"],
                },
                {"text": "Someone will call", "owner": "Rahul", "due": None, "citations": ["S2"]},
            ]
        },
        lines,
        Exchange(),
        0,
    )
    assert [(i.text, i.owner, i.due) for i in items] == [
        ("Priya will send the deck", "Priya", "शुक्रवार"),  # the deadline as said
        ("Someone will call", None, None),  # a name the lines never say: unknown
    ]

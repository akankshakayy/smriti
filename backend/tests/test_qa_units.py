"""The Q&A agent's checks on what the LLM writes: the plan, claims and citations,
and the verifier's verdicts. Synthetic examples only."""

from datetime import date

import pytest

from smriti_backend.llm import get_prompt
from smriti_backend.qa.claims import (
    QAOutputError,
    parse_answer,
    parse_verdicts,
    plan_searches,
)

CITABLE = {"R1": ("seg-a", "seg-b"), "R2": ("seg-c",), "S3": ("seg-d",)}


def test_the_question_is_always_searched_first_then_the_plan_deduplicated() -> None:
    reply = (
        '{"searches": [{"query": "DMT launch", "date_from": "2026-10-01", "date_to": "2026-10-31"},'
        ' {"query": "dmt launch", "date_from": "2026-10-01", "date_to": "2026-10-31"},'
        ' {"query": "डीएमटी लॉन्च"}, {"query": "x"}, {"query": 7}, "junk"]}'
    )
    searches, problem = plan_searches(reply, "When is the DMT launch?", 5)

    assert problem is None
    assert [s.query for s in searches] == ["When is the DMT launch?", "DMT launch", "डीएमटी लॉन्च"]
    assert searches[1].date_from == date(2026, 10, 1) and searches[1].date_to == date(2026, 10, 31)
    assert searches[1].arguments() == {
        "query": "DMT launch",
        "date_from": "2026-10-01",
        "date_to": "2026-10-31",
    }


def test_a_broken_plan_still_searches_the_question() -> None:
    for reply in ("not json", "[1, 2]", '{"searches": "DMT"}'):
        searches, problem = plan_searches(reply, "Budget review kab hai?", 3)
        assert [s.query for s in searches] == ["Budget review kab hai?"]
        assert problem


def test_plan_drops_bad_dates_and_caps_the_count() -> None:
    reply = (
        '{"searches": [{"query": "budget", "date_from": "last week"},'
        ' {"query": "office", "date_from": "2026-11-10", "date_to": "2026-11-01"},'
        ' {"query": "launch"}, {"query": "hiring"}]}'
    )
    searches, _ = plan_searches(reply, "What happened?", 3)
    assert [(s.query, s.date_from, s.date_to) for s in searches] == [
        ("What happened?", None, None),
        ("budget", None, None),
        ("office", None, None),  # an inverted range is searched without dates
    ]


def test_claims_keep_only_citable_refs_and_map_them_to_segments() -> None:
    reply = """```json
    {"answer": [
      {"text": "The launch moved to March.", "citations": ["[R1]", "G1", "R9"]},
      {"text": "Budget review is on Friday.", "citations": "R2, S3"},
      {"text": "Priya owns it.", "citations": ["G1"]},
      {"text": "Unsupported guess.", "citations": []},
      {"text": "  ", "citations": ["R1"]}
    ]}
    ```"""
    parsed = parse_answer(reply, CITABLE, max_claims=5)

    assert [(c.text, c.refs, c.cites) for c in parsed.claims] == [
        ("The launch moved to March.", ["R1"], ["seg-a", "seg-b"]),
        ("Budget review is on Friday.", ["R2", "S3"], ["seg-c", "seg-d"]),
    ]
    assert parsed.dropped == [
        {"text": "Priya owns it.", "reason": "cites no meeting passage"},
        {"text": "Unsupported guess.", "reason": "cites no meeting passage"},
    ]


def test_claims_over_the_limit_are_dropped_and_an_empty_answer_is_fine() -> None:
    reply = '{"answer": [{"text": "a", "citations": ["R1"]}, {"text": "b", "citations": ["R2"]}]}'
    parsed = parse_answer(reply, CITABLE, max_claims=1)
    assert [c.text for c in parsed.claims] == ["a"]
    assert parsed.dropped == [{"text": "b", "reason": "over the claim limit"}]
    assert parse_answer('{"answer": []}', CITABLE, 3).claims == []
    assert parse_answer("{}", CITABLE, 3).claims == []


def test_an_answer_that_is_not_json_is_an_error_worth_retrying() -> None:
    with pytest.raises(QAOutputError):
        parse_answer("The launch moved to March [R1].", CITABLE, 3)
    with pytest.raises(QAOutputError):
        parse_answer('{"answer": "March"}', CITABLE, 3)


def test_only_an_explicit_true_verdict_supports_a_claim() -> None:
    reply = """{"verdicts": [
      {"claim": "C1", "supported": true, "reason": "R1 says it"},
      {"claim": "c2", "supported": "true", "reason": "string, not true"},
      {"claim": "C3", "supported": false, "reason": "adds a deadline"},
      {"claim": "C9", "supported": true},
      {"claim": "C1", "supported": false}
    ]}"""
    verdicts = parse_verdicts(reply, ["C1", "C2", "C3", "C4"])
    assert verdicts == {
        "C1": (True, "R1 says it"),
        "C2": (False, "string, not true"),
        "C3": (False, "adds a deadline"),
    }  # C4: no verdict at all; the caller drops it
    with pytest.raises(QAOutputError):
        parse_verdicts('{"ok": true}', ["C1"])


def test_the_qa_prompts_render_with_their_variables() -> None:
    plan = get_prompt("qa.plan", 1).render(
        question="DMT?", today="2026-11-22", max_searches="3", tool_schema="{}"
    )
    assert "<question>DMT?</question>" in plan.messages[-1]["content"]
    answer = get_prompt("qa.answer", 1).render(
        context="<question>\n<text>DMT?</text>\n</question>",
        today="2026-11-22",
        language="English",
        max_claims="6",
    )
    assert "never cite them" in answer.messages[0]["content"]
    verify = get_prompt("qa.verify", 1).render(question="DMT?", claims="<claim/>")
    assert "You did not write the claims" in verify.messages[0]["content"]

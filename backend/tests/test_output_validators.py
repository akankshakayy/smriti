"""Plan 6.4: output validators: reply schemas, citations, no PII in outputs, and
the channel guard for anything that leaves the app. Synthetic data only."""

import uuid

import pytest

from smriti_backend.guardrails.output import (
    AnswerReply,
    OutputSchemaError,
    PlanReply,
    PointsReply,
    SummaryReply,
    VerdictReply,
    check_schema,
    for_channel,
    scrub_payload,
    scrub_text,
)
from smriti_backend.pii.detect import verhoeff_check_digit
from smriti_backend.qa.claims import QAOutputError, parse_answer, parse_verdicts, plan_searches
from smriti_worker.summarize import Exchange, Line, check_items, parse_reply

AADHAAR = "23456789012" + verhoeff_check_digit("23456789012")


@pytest.mark.parametrize(
    ("schema", "data"),
    [
        (SummaryReply, {"summary": "one long string"}),
        (SummaryReply, {"decisions": {"text": "x"}}),
        (PointsReply, {"text": "no points key"}),
        (PlanReply, {"searches": "DMT"}),
        (AnswerReply, {"answer": "March"}),
        (VerdictReply, {"verdicts": {"C1": True}}),
    ],
)
def test_wrong_shapes_are_refused(schema: type, data: object) -> None:
    with pytest.raises(OutputSchemaError):
        check_schema(schema, data)


def test_harmless_variants_small_models_produce_are_accepted() -> None:
    check_schema(SummaryReply, {"summary": [{"text": "x", "citations": "S1, S2"}], "extra": 1})
    check_schema(AnswerReply, {"answer": [{"text": "x", "citations": 3}, "plain claim"]})
    check_schema(AnswerReply, {})
    check_schema(VerdictReply, {"verdicts": [{"claim": "C1", "supported": "true"}]})


def test_replies_with_the_wrong_shape_fail_the_way_their_stage_expects() -> None:
    with pytest.raises(QAOutputError):
        parse_answer('{"answer": "March"}', {"R1": ("s",)}, 3)
    with pytest.raises(QAOutputError):
        parse_verdicts('{"verdicts": {"C1": true}}', ["C1"])
    searches, problem = plan_searches('{"searches": "DMT"}', "When is the DMT launch?", 3)
    assert [s.query for s in searches] == ["When is the DMT launch?"] and problem
    from smriti_worker.summarize import SummaryOutputError

    with pytest.raises(SummaryOutputError):
        parse_reply('{"summary": "one long string"}')


def test_pii_is_scrubbed_from_text_and_payloads() -> None:
    assert scrub_text(f"Aadhaar {AADHAAR} noted") == ("Aadhaar [AADHAAR] noted", ["aadhaar"])
    assert scrub_text("nothing here") == ("nothing here", [])
    clean, kinds = scrub_payload({"a": ["call 9876543210"], "b": {"c": "PAN ABCPE1234F"}, "n": 5})
    assert clean == {"a": ["call [PHONE]"], "b": {"c": "PAN [PAN]"}, "n": 5}
    assert sorted(kinds) == ["pan", "phone"]


def test_ids_in_payloads_are_never_taken_for_pii() -> None:
    # The grant id that once read as an Aadhaar number: 61693019-6119 is 12 digits
    # with a valid Verhoeff check, but the whole string is an identifier.
    grant = "61693019-6119-416f-8eb1-5c2488a8354a"
    assert scrub_text(grant)[0].startswith("[AADHAAR]")  # free text still errs on caution
    clean, kinds = scrub_payload({"grant_id": grant, "ids": [grant], "note": f"Aadhaar {AADHAAR}"})
    assert clean == {"grant_id": grant, "ids": [grant], "note": "Aadhaar [AADHAAR]"}
    assert kinds == ["aadhaar"]
    for _ in range(2000):  # random ids pass through untouched
        rid = str(uuid.uuid4())
        assert scrub_payload({"id": rid})[0] == {"id": rid}


def test_answer_claims_lose_pii_and_say_so() -> None:
    reply = f'{{"answer": [{{"text": "Her Aadhaar is {AADHAAR}.", "citations": ["R1"]}}]}}'
    parsed = parse_answer(reply, {"R1": ("seg-1",)}, 3)
    assert [c.text for c in parsed.claims] == ["Her Aadhaar is [AADHAAR]."]
    assert parsed.dropped == [
        {"text": "Her Aadhaar is [AADHAAR].", "reason": "PII redacted: aadhaar"}
    ]


def test_summary_items_lose_pii_and_numbers_are_never_owners_or_deadlines() -> None:
    lines = [
        Line("S1", uuid.uuid4(), 0, "mic", "Speaker 1", "Call 9876543210 by Friday"),
        Line("S2", uuid.uuid4(), 5000, "mic", "Speaker 2", "Priya sends the deck"),
    ]
    data = {
        "action_items": [
            {"text": "Call 9876543210", "owner": "9876543210", "due": "Friday",
             "citations": ["S1"]},
            {"text": "Send the deck", "owner": "Priya", "due": "9876543210", "citations": ["S2"]},
        ]
    }  # fmt: skip
    exchange = Exchange()
    items = check_items(data, lines, exchange, 1)
    assert [(i.text, i.owner, i.due) for i in items] == [
        ("Call [PHONE]", None, "Friday"),
        ("Send the deck", "Priya", None),
    ]
    assert sum(1 for d in exchange.dropped if d["why"] == "PII redacted from the output") == 3


def test_the_channel_guard_needs_citations_and_removes_pii() -> None:
    message = {
        "kind": "summary_digest",
        "body": f"Aadhaar {AADHAAR} came up",
        "claims": [{"text": "Call 9876543210", "citations": ["seg-1"]}],
    }
    sent = for_channel(message)
    assert sent["body"] == "Aadhaar [AADHAAR] came up"
    assert sent["claims"] == [{"text": "Call [PHONE]", "citations": ["seg-1"]}]
    assert message["body"].endswith("came up") and AADHAAR in message["body"]  # not mutated
    with pytest.raises(OutputSchemaError, match="without a citation"):
        for_channel({"kind": "digest", "claims": [{"text": "uncited", "citations": []}]})
    with pytest.raises(OutputSchemaError):
        for_channel({"body": "no kind"})

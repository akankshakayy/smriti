"""Summarize-stage logic without a database: numbering, chunking and, above all,
that nothing the LLM says is kept without evidence in the transcript (rule 3)."""

import json
import uuid
from collections.abc import Sequence

import pytest

from smriti_backend.conversations.models import TrackSource, TranscriptSegment
from smriti_backend.llm import Message
from smriti_backend.summaries.models import SummaryItemKind
from smriti_worker.summarize import (
    Exchange,
    Line,
    SummaryOutputError,
    check_items,
    chunk_lines,
    number_lines,
    parse_reply,
    summarize_lines,
)


def line(ref: str, text: str, speaker: str | None = "Speaker 1", start_ms: int = 0) -> Line:
    return Line(ref, uuid.uuid4(), start_ms, "mic", speaker, text)


LINES = [
    line("S1", "Chalo, launch ki baat karte hain.", "Speaker 1", 0),
    line("S2", "Priya will send the deck by Friday.", "Speaker 2", 5000),
    line("S3", "Main pricing page update kar dunga.", "Speaker 1", 9000),
    line("S4", "Okay, we go with the March launch then.", "Speaker 2", 14000),
]


class FakeLLM:
    model_name = "fake-llm:test"

    def __init__(self, replies: Sequence[object]) -> None:
        self.replies = [r if isinstance(r, str) else json.dumps(r) for r in replies]
        self.calls: list[list[Message]] = []

    def complete_json(self, messages: list[Message]) -> str:
        self.calls.append(messages)
        return self.replies[len(self.calls) - 1]


def test_lines_are_numbered_in_time_order() -> None:
    conversation, transcript = uuid.uuid4(), uuid.uuid4()
    segments = [
        TranscriptSegment(id=uuid.uuid4(), conversation_id=conversation, transcript_id=transcript,
                          source=src, speaker_label=None, start_ms=start, end_ms=start + 1, text=t)
        for src, start, t in [(TrackSource.SYSTEM, 2000, "b"), (TrackSource.MIC, 0, " a \n x")]
    ]  # fmt: skip

    lines = number_lines(segments)

    assert [(ln.ref, ln.text, ln.source) for ln in lines] == [
        ("S1", "a x", "mic"),
        ("S2", "b", "system"),
    ]
    assert lines[1].render() == "[S2] 00:00:02 unknown speaker, system: b"


def test_chunks_keep_lines_whole_and_in_order() -> None:
    lines = [line(f"S{i}", "x" * 40) for i in range(1, 8)]
    size = len(lines[0].render()) + 1

    chunks = chunk_lines(lines, size * 3)

    assert [[ln.ref for ln in c] for c in chunks] == [
        ["S1", "S2", "S3"], ["S4", "S5", "S6"], ["S7"],
    ]  # fmt: skip
    long = line("S9", "y" * 500)
    assert chunk_lines([long, lines[0]], 100) == [[long], [lines[0]]]


def test_parse_reply_accepts_fenced_json_and_rejects_the_rest() -> None:
    assert parse_reply('```json\n{"summary": []}\n```') == {"summary": []}
    with pytest.raises(SummaryOutputError):
        parse_reply("Sure! Here is the summary.")
    with pytest.raises(SummaryOutputError):
        parse_reply("[1, 2]")


def test_items_without_a_real_citation_are_dropped() -> None:
    exchange = Exchange()
    items = check_items(
        {
            "summary": [
                {"text": "Launch discussed", "citations": ["S1"]},
                {"text": "Invented point", "citations": ["S99"]},
                {"text": "No evidence at all", "citations": []},
                {"text": "", "citations": ["S1"]},
            ],
            "decisions": [
                {"text": "March launch", "citations": ["[s4]", "S4"]},
                {"text": "Bare numbers", "citations": [2, "3"]},
            ],
        },
        LINES,
        exchange,
        part=1,
    )

    assert [(i.kind, i.text, i.refs) for i in items] == [
        (SummaryItemKind.POINT, "Launch discussed", ["S1"]),
        (SummaryItemKind.DECISION, "March launch", ["S4"]),
        (SummaryItemKind.DECISION, "Bare numbers", ["S2", "S3"]),
    ]
    assert sorted(d["why"] for d in exchange.dropped) == [
        "no text", "no valid citation", "no valid citation",
    ]  # fmt: skip


def test_owner_and_due_need_evidence_in_the_cited_lines() -> None:
    exchange = Exchange()
    items = check_items(
        {
            "commitments": [
                # Named in the cited line: kept.
                {"text": "Send the deck", "owner": "Priya", "due": "Friday", "citations": ["S2"]},
                # The speaker commits themselves: their anonymous label is the owner.
                {
                    "text": "Update pricing page",
                    "owner": "Speaker 1",
                    "due": "tomorrow",
                    "citations": ["S3"],
                },
            ],
            "action_items": [
                # A guessed name and date that the transcript never says: unknown.
                {
                    "text": "Book the venue",
                    "owner": "Rahul",
                    "due": "2026-11-05",
                    "citations": ["S1"],
                },
                {"text": "Review deck", "owner": "unknown", "due": None, "citations": ["S2"]},
            ],
        },  # fmt: skip
        LINES,
        exchange,
        part=1,
    )

    assert [(i.text, i.owner, i.due) for i in items] == [
        ("Send the deck", "Priya", "Friday"),
        ("Update pricing page", "Speaker 1", None),
        ("Book the venue", None, None),
        ("Review deck", None, None),
    ]
    assert sorted(d["why"] for d in exchange.dropped) == [
        "due date not in the cited lines",
        "due date not in the cited lines",
        "owner not in the cited lines",
    ]


def test_a_speaker_label_is_not_an_owner_of_someone_elses_line() -> None:
    items = check_items(
        {"action_items": [{"text": "Send deck", "owner": "Speaker 1", "citations": ["S2"]}]},
        LINES,
        Exchange(),
        part=1,
    )
    assert items[0].owner is None


def test_non_list_section_is_an_output_error() -> None:
    with pytest.raises(SummaryOutputError):
        check_items({"decisions": "none"}, LINES, Exchange(), part=1)


def test_single_part_needs_one_call() -> None:
    llm = FakeLLM([
        {"summary": [{"text": "Launch planning", "citations": ["S1", "S4"]}],
         "decisions": [{"text": "Launch in March", "citations": ["S4"]}],
         "commitments": [], "action_items": []},
    ])  # fmt: skip

    items, exchange = summarize_lines(LINES, llm, max_chars=10_000, language="English")

    assert len(llm.calls) == 1
    assert (
        "[S2] 00:00:05 Speaker 2, mic: Priya will send the deck by Friday."
        in (llm.calls[0][1]["content"])
    )
    assert "English" in llm.calls[0][0]["content"]
    assert [(i.kind, i.refs) for i in items] == [
        (SummaryItemKind.POINT, ["S1", "S4"]),
        (SummaryItemKind.DECISION, ["S4"]),
    ]
    assert exchange.calls[0]["reply"] == llm.replies[0]


def one_line_per_part() -> int:
    """A chunk size that puts every line of LINES in a part of its own."""
    return max(len(ln.render()) for ln in LINES) + 1


def test_parts_are_merged_with_citations_carried_through() -> None:
    llm = FakeLLM([
        {"summary": [{"text": "Launch talk", "citations": ["S1"]}]},
        {"summary": [{"text": "Deck", "citations": ["S2"]}],
         "action_items": [{"text": "Send the deck", "owner": "Priya", "citations": ["S2"]}]},
        {"summary": [{"text": "Pricing", "citations": ["S3"]}],
         "action_items": [{"text": "send the deck", "citations": ["S3"]}]},
        {"summary": [{"text": "March launch", "citations": ["S4"]}]},
        {"summary": [{"text": "Launch prep", "citations": ["P1", "P2"]},
                     {"text": "Pricing for March", "citations": ["P3", "P4", "P9"]},
                     {"text": "Uncited", "citations": []}]},
    ])  # fmt: skip

    items, exchange = summarize_lines(LINES, llm, one_line_per_part(), language="English")

    assert [c["step"] for c in exchange.calls] == ["extract"] * 4 + ["merge"]
    assert "[P2] Deck" in llm.calls[4][1]["content"]
    assert [(i.kind, i.text, i.refs, i.owner) for i in items] == [
        (SummaryItemKind.POINT, "Launch prep", ["S1", "S2"], None),
        (SummaryItemKind.POINT, "Pricing for March", ["S3", "S4"], None),
        # The same action in two parts becomes one item citing both.
        (SummaryItemKind.ACTION_ITEM, "Send the deck", ["S2", "S3"], "Priya"),
    ]
    assert any(d.get("why") == "no text or citation" for d in exchange.dropped)


def test_unusable_merge_keeps_the_parts_points() -> None:
    llm = FakeLLM([
        {"summary": [{"text": "A", "citations": ["S1"]}]},
        {"summary": []},
        {"summary": [{"text": "B", "citations": ["S3"]}]},
        {"summary": []},
        "not json",
    ])  # fmt: skip

    items, exchange = summarize_lines(LINES, llm, one_line_per_part(), language="English")

    assert [(i.text, i.refs) for i in items] == [("A", ["S1"]), ("B", ["S3"])]
    assert "unusable merge" in exchange.dropped[-1]["why"]


def test_no_lines_no_call() -> None:
    llm = FakeLLM([])
    assert summarize_lines([], llm, 1000, "English") == ([], Exchange())
    assert llm.calls == []

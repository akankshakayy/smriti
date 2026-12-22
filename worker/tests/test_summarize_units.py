"""Summarize-stage logic without a database: numbering, chunking and, above all,
that nothing the LLM says is kept without evidence in the transcript (rule 3)."""

import uuid

import pytest

from smriti_backend.conversations.models import TrackSource, TranscriptSegment
from smriti_backend.llm.testing import fake_gateway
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
        ("Update pricing page", None, None),  # 10.67: a label is never an owner
        ("Book the venue", None, None),
        ("Review deck", None, None),
    ]
    assert sorted(d["why"] for d in exchange.dropped) == [
        "anonymous speaker is not an owner",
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
    gateway, llm, store = fake_gateway([
        {"summary": [{"text": "Launch planning", "citations": ["S1", "S4"]}],
         "decisions": [{"text": "Launch in March", "citations": ["S4"]}],
         "commitments": [], "action_items": []},
    ])  # fmt: skip

    conversation_id = uuid.uuid4()
    items, exchange = summarize_lines(LINES, gateway, 10_000, "English", conversation_id)

    assert len(llm.calls) == 1
    assert (
        "[S2] 00:00:05 Speaker 2, mic: Priya will send the deck by Friday."
        in (llm.calls[0][1]["content"])
    )
    assert "English" in llm.calls[0][0]["content"]
    assert llm.calls[0][1]["content"].startswith("<meeting_transcript>\n[S1] ")
    assert [(i.kind, i.refs) for i in items] == [
        (SummaryItemKind.POINT, ["S1", "S4"]),
        (SummaryItemKind.DECISION, ["S4"]),
    ]
    # The call is recorded as a snapshot: template, the lines it saw, and the reply.
    (snapshot,) = store.snapshots
    assert exchange.calls == [{"step": "extract", "part": 1, "snapshot_id": str(snapshot.id)}]
    assert (snapshot.template_name, snapshot.template_version) == ("summary.extract", 8)
    assert (snapshot.purpose, snapshot.conversation_id) == ("summarize.extract", conversation_id)
    assert [(c["source"], c["id"], c["ref"]) for c in snapshot.context] == [
        ("transcript_segment", str(ln.segment_id), ln.ref) for ln in LINES
    ]
    assert snapshot.output == llm.replies[0]
    assert {i.snapshot_id for i in items} == {snapshot.id}


def one_line_per_part() -> int:
    """A chunk size that puts every line of LINES in a part of its own."""
    return max(len(ln.render()) for ln in LINES) + 1


def test_parts_are_merged_with_citations_carried_through() -> None:
    gateway, llm, store = fake_gateway([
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

    items, exchange = summarize_lines(LINES, gateway, one_line_per_part(), "English")

    assert [c["step"] for c in exchange.calls] == ["extract"] * 4 + ["merge"]
    # The merge's context is the extract snapshots that produced its input points.
    merge = store.snapshots[-1]
    assert (merge.template_name, merge.purpose) == ("summary.merge", "summarize.merge")
    assert [(c["ref"], c["id"]) for c in merge.context] == [
        (f"P{i}", str(s.id)) for i, s in enumerate(store.snapshots[:4], start=1)
    ]
    assert {i.snapshot_id for i in items[:2]} == {merge.id}
    assert "[P2] Deck" in llm.calls[4][1]["content"]
    assert [(i.kind, i.text, i.refs, i.owner) for i in items] == [
        (SummaryItemKind.POINT, "Launch prep", ["S1", "S2"], None),
        (SummaryItemKind.POINT, "Pricing for March", ["S3", "S4"], None),
        # The same action in two parts becomes one item citing both.
        (SummaryItemKind.ACTION_ITEM, "Send the deck", ["S2", "S3"], "Priya"),
    ]
    assert any(d.get("why") == "no text or citation" for d in exchange.dropped)


def test_unusable_merge_keeps_the_parts_points() -> None:
    gateway, _llm, _store = fake_gateway([
        {"summary": [{"text": "A", "citations": ["S1"]}]},
        {"summary": []},
        {"summary": [{"text": "B", "citations": ["S3"]}]},
        {"summary": []},
        "not json",
    ])  # fmt: skip

    items, exchange = summarize_lines(LINES, gateway, one_line_per_part(), "English")

    assert [(i.text, i.refs) for i in items] == [("A", ["S1"]), ("B", ["S3"])]
    assert "unusable merge" in exchange.dropped[-1]["why"]


def test_no_lines_no_call() -> None:
    gateway, llm, store = fake_gateway()
    assert summarize_lines([], gateway, 1000, "English") == ([], Exchange())
    assert llm.calls == store.snapshots == []


def test_parts_are_summarized_at_once_and_kept_in_order() -> None:
    """SUMMARY_PARALLEL (10.25): independent parts go out together; each part's items
    still cite only its own lines, in transcript order."""
    import json
    import re
    import threading
    import time

    from smriti_backend.llm.gateway import LLMGateway
    from smriti_backend.llm.testing import ChatResult, MemorySnapshotStore, ScriptedChatClient

    class Slow(ScriptedChatClient):
        def __init__(self) -> None:
            super().__init__()
            self.running = self.peak = 0
            self.lock = threading.Lock()

        def complete_json(self, messages: list) -> ChatResult:  # type: ignore[override]
            with self.lock:
                self.running += 1
                self.peak = max(self.peak, self.running)
            time.sleep(0.05)
            ref = re.findall(r"\[(S\d+)", messages[-1]["content"])[0]
            with self.lock:
                self.running -= 1
            reply = {"decisions": [{"text": f"Decided in {ref}.", "citations": [ref]}]}
            return ChatResult(json.dumps(reply), 10, 5, "stop")

    lines = [
        line(f"S{n}", f"decision number {n} " + "x" * 80, start_ms=n * 1000) for n in range(1, 5)
    ]
    client = Slow()
    gateway = LLMGateway(client, MemorySnapshotStore())
    items, exchange = summarize_lines(lines, gateway, 120, "English", parallel=4)
    assert client.peak > 1
    assert [i.text for i in items] == [f"Decided in S{n}." for n in range(1, 5)]
    assert [c["part"] for c in exchange.calls] == [1, 2, 3, 4]


def test_an_unclear_line_is_never_evidence() -> None:
    """10.37: the LLM sees "[unclear]" and a citation to it does not count."""
    conversation, transcript = uuid.uuid4(), uuid.uuid4()
    segments = [
        TranscriptSegment(id=uuid.uuid4(), conversation_id=conversation, transcript_id=transcript,
                          source=TrackSource.MIC, speaker_label=None, start_ms=start,
                          end_ms=start + 1, text=t)
        for start, t in [(0, "we ship in March"), (2000, "kuch to bola")]
    ]  # fmt: skip
    lines = number_lines(segments, unclear={segments[1].id})
    assert [(ln.text, ln.unclear) for ln in lines] == [
        ("we ship in March", False),
        ("[unclear]", True),
    ]
    exchange = Exchange()
    items = check_items(
        {"decisions": [
            {"text": "March launch", "citations": ["S1", "S2"]},
            {"text": "Made up", "citations": ["S2"]},
        ]},
        lines,
        exchange,
        part=1,
    )  # fmt: skip
    assert [(i.text, i.refs) for i in items] == [("March launch", ["S1"])]
    assert [d["why"] for d in exchange.dropped] == ["no valid citation"]

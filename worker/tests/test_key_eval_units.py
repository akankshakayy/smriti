"""Answer-key scoring pieces (10.56, 10.57): labelled stretches, overlap / unsure left
out, exclusive single-speaker spans, held-out blocks, the keep rule. Synthetic only."""

import uuid

from smriti_worker.diar_score import Turn
from smriti_worker.key_eval import (
    BLOCK_MS,
    Span,
    exclusive_spans,
    held_out,
    key_spans,
    not_worse,
    reference,
    subtract,
)

A, B = uuid.uuid4(), uuid.uuid4()


def line(start: int, end: int, speaker: dict, source: str = "mic") -> dict:
    return {
        "id": f"{start}",
        "source": source,
        "start_ms": start,
        "end_ms": end,
        "speaker": speaker,
    }


def test_subtract() -> None:
    assert subtract([(0, 10)], [(2, 4), (6, 7)]) == [(0, 2), (4, 6), (7, 10)]
    assert subtract([(0, 10)], []) == [(0, 10)]
    assert subtract([(0, 10)], [(0, 10)]) == []


def test_people_guests_and_enrolment() -> None:
    lines = [
        line(0, 5000, {"kind": "person", "user_id": str(A)}),
        line(5000, 9000, {"kind": "person", "user_id": str(B)}),  # B has no voiceprint
        line(9000, 12000, {"kind": "guest", "guest": 3}),
        line(12000, 30000, {"kind": "person", "user_id": str(A)}),
    ]
    spans = key_spans(lines, [[0, 20000]], voiced={A})
    assert [s.person for s in spans] == [f"u:{A}", f"n:p{B}", "n:g3", f"u:{A}"]
    assert spans[-1].end_ms == 20000  # cut at the labelled stretch's edge


def test_overlap_and_unsure_are_left_out_of_both_sides() -> None:
    lines = [
        line(0, 10000, {"kind": "person", "user_id": str(A)}),
        line(4000, 6000, {"kind": "overlap"}),
        line(10000, 12000, {"kind": "unsure"}),
    ]
    spans = key_spans(lines, [[0, 12000]], voiced={A})
    turns = [Turn("mic", 0, 12000, "Speaker 1")]
    ref, hyp, left = reference(spans, [[0, 12000]], turns)
    assert [(r.start_ms, r.end_ms) for r in ref] == [(0, 10000)]
    assert [(t.start_ms, t.end_ms) for t in hyp] == [(0, 4000), (6000, 10000)]
    assert left["overlap_seconds"] == 2.0 and left["unsure_seconds"] == 2.0


def test_any_number_of_speakers() -> None:
    lines = [line(i * 1000, i * 1000 + 900, {"kind": "guest", "guest": i + 1}) for i in range(40)]
    spans = key_spans(lines, [[0, 40000]], voiced=set())
    ref, _, _ = reference(spans, [[0, 40000]], [])
    assert len({r.person for r in ref}) == 40


def test_exclusive_spans_drop_time_shared_with_another_person() -> None:
    spans = [
        Span("mic", 0, 10000, "person", f"u:{A}"),
        Span("mic", 8000, 12000, "guest", "n:g1"),
        Span("mic", 2000, 3000, "overlap", None),
        Span("system", 0, 10000, "person", "n:g2"),  # another track does not matter
    ]
    out = {(s.person, s.start_ms, s.end_ms) for s in exclusive_spans(spans)}
    assert (f"u:{A}", 0, 2000) in out and (f"u:{A}", 3000, 8000) in out
    assert ("n:g1", 10000, 12000) in out and ("n:g2", 0, 10000) in out
    assert not any(p == f"u:{A}" and e > 8000 for p, _, e in out)


def test_held_out_blocks_alternate() -> None:
    assert not held_out(Span("mic", 0, 1000, "person", "x"))
    assert held_out(Span("mic", BLOCK_MS + 1, BLOCK_MS + 2000, "person", "x"))
    assert not held_out(Span("mic", 2 * BLOCK_MS, 2 * BLOCK_MS + 9, "person", "x"))


def test_keep_only_when_wrong_names_do_not_rise() -> None:
    before = {"wrong": 1, "wrong_rate": 0.1}
    assert not_worse(before, {"wrong": 1, "wrong_rate": 0.08})
    assert not not_worse(before, {"wrong": 2, "wrong_rate": 0.09})
    assert not not_worse(before, {"wrong": 1, "wrong_rate": 0.2})

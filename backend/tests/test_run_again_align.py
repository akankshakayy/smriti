"""Run again (10.62): two versions' lines side by side, moment by moment."""

import uuid

from smriti_backend.runs.service import Line, align


def line(start: int, end: int, text: str) -> Line:
    return Line(uuid.uuid4(), "mic", start, end, "Speaker 1", text)


def test_overlapping_lines_share_a_moment() -> None:
    a = [line(0, 4000, "hello team"), line(5000, 9000, "the budget is ready")]
    b = [line(0, 3800, "hello team"), line(5000, 7000, "the budget"), line(7000, 9000, "is ready")]
    rows = align(a, b)
    assert [(len(r.a), len(r.b)) for r in rows] == [(1, 1), (1, 2)]
    assert rows[0].similarity == 100
    assert 90 <= rows[1].similarity <= 100


def test_a_line_only_one_version_heard_is_its_own_moment() -> None:
    rows = align([line(0, 1000, "yes")], [line(0, 1000, "yes"), line(3000, 4000, "maybe")])
    assert [(len(r.a), len(r.b)) for r in rows] == [(1, 1), (0, 1)]
    assert rows[1].similarity == 0

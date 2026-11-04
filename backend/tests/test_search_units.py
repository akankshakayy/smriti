"""Chunking and rank fusion, without a database."""

import uuid

from smriti_backend.search.chunks import SegmentRow, build_chunks, search_text
from smriti_backend.search.service import fuse, tsquery


def seg(
    i: int, start_s: float, end_s: float, label: str | None, text: str, source: str = "mic"
) -> SegmentRow:
    return SegmentRow(f"s{i}", source, label, int(start_s * 1000), int(end_s * 1000), text)


def test_a_chunk_is_a_speaker_turn() -> None:
    segments = [
        seg(1, 0, 4, "Speaker 1", "Launch ki baat karte hain."),
        seg(2, 4, 8, "Speaker 1", "Budget final hai?"),
        seg(3, 8, 10, "Speaker 2", "Haan, final."),
        seg(4, 10, 14, "Speaker 1", "Theek hai."),
    ]

    chunks = build_chunks(segments, {"Speaker 2": "Priya"}, max_ms=60_000, min_ms=30_000)

    assert [(c.speakers, c.segment_ids) for c in chunks] == [
        (["Speaker 1"], ["s1", "s2"]),
        (["Priya"], ["s3"]),  # the display name a person gave the label
        (["Speaker 1"], ["s4"]),
    ]
    assert [c.speaker_labels for c in chunks] == [["Speaker 1"], ["Speaker 2"], ["Speaker 1"]]
    assert chunks[0].text == "Launch ki baat karte hain. Budget final hai?"
    assert (chunks[0].start_ms, chunks[0].end_ms) == (0, 8_000)


def test_long_turns_are_cut_at_about_30_to_60_seconds() -> None:
    segments = [seg(i, i * 10, i * 10 + 10, "Speaker 1", f"part {i}") for i in range(15)]  # 150 s

    chunks = build_chunks(segments, {}, max_ms=60_000, min_ms=30_000)

    lengths = [(c.end_ms - c.start_ms) / 1000 for c in chunks]
    assert all(30 <= n <= 60 for n in lengths[:-1]), lengths
    assert sum(len(c.segment_ids) for c in chunks) == 15  # every segment once


def test_tracks_and_unlabelled_text_are_chunked_too() -> None:
    segments = [
        seg(1, 0, 5, None, "raw mic line"),
        seg(2, 1, 4, None, "raw system line", source="system"),
        seg(3, 5, 9, None, "more mic"),
        seg(4, 9, 9, None, "   "),  # nothing to search
    ]

    chunks = build_chunks(segments, {}, max_ms=60_000, min_ms=30_000)

    assert [(c.source, c.segment_ids, c.speakers) for c in chunks] == [
        ("mic", ["s1"], []),
        ("system", ["s2"], []),
        ("mic", ["s3"], []),
    ]


def test_search_text_carries_both_spellings() -> None:
    assert search_text("मीटिंग कल") == "मीटिंग कल miting kl"
    assert "miting" in search_text("Meeting kal")


def test_reciprocal_rank_fusion() -> None:
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    scores = fuse([[a, b], [b, c]], k=60)

    assert scores[b] == 1 / 62 + 1 / 61  # found by both paths: first
    assert scores[a] == 1 / 61 and scores[c] == 1 / 62
    assert sorted(scores, key=lambda i: -scores[i])[0] == b


def test_tsquery_quotes_terms_and_makes_phrases() -> None:
    assert (
        tsquery([["dmt"], ["money", "transfer"], ["it's"]])
        == "'dmt' | ('money' <-> 'transfer') | 'it''s'"
    )

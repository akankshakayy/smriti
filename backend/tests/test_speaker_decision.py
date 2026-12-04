"""When a speaker gets a suggested name (plan 10.36): unknown is better than wrong.
Pure rules; synthetic numbers only."""

import uuid
from dataclasses import dataclass

from smriti_backend.speaker_id.decision import (
    Outcome,
    Reason,
    Rules,
    Speech,
    decide,
    overlapping,
    sort_speech,
)

A, B, C = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
RULES = Rules(threshold=0.5, margin=0.1, min_speech=10, piece_min_score=0.3, consistency=0.8)


@dataclass
class L:
    start_ms: int
    end_ms: int
    source: str = "mic"
    id: uuid.UUID = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        self.id = self.id or uuid.uuid4()


def enough(seconds: float = 30) -> Speech:
    return Speech(clean=[L(0, int(seconds * 1000))], total_seconds=seconds)


def agreeing(user: uuid.UUID, n: int = 5) -> list:
    return [(4.0, {user: 0.6, B: 0.1})] * n


def test_a_clear_match_is_suggested() -> None:
    d = decide({A: 0.72, B: 0.40}, agreeing(A), enough(), RULES)
    assert d.outcome == Outcome.SUGGESTED and d.reason is None
    assert (d.best_user, d.best_score, d.second_user, d.consistency) == (A, 0.72, B, 1.0)


def test_nobody_enrolled_to_compare_with() -> None:
    assert decide({}, [], enough(), RULES).reason == Reason.NOT_ENROLLED


def test_below_the_threshold_matches_nobody_enrolled() -> None:
    d = decide({A: 0.45, B: 0.1}, agreeing(A), enough(), RULES)
    assert (d.outcome, d.reason, d.best_score) == (Outcome.UNKNOWN, Reason.NOT_ENROLLED, 0.45)


def test_too_close_to_the_second_best_could_be_either() -> None:
    d = decide({A: 0.70, B: 0.64}, agreeing(A), enough(), RULES)
    assert (d.reason, d.best_user, d.second_user) == (Reason.AMBIGUOUS, A, B)
    # a clear margin with only one candidate is fine
    assert decide({A: 0.7}, agreeing(A), enough(), RULES).outcome == Outcome.SUGGESTED


def test_too_little_clean_speech_and_too_faint() -> None:
    short = Speech(clean=[L(0, 6000)], total_seconds=6)
    assert decide({A: 0.9}, agreeing(A), short, RULES).reason == Reason.NOT_ENOUGH_SPEECH
    faint = Speech(clean=[L(0, 6000)], total_seconds=20, faint_seconds=14)
    assert decide({A: 0.9}, agreeing(A), faint, RULES).reason == Reason.TOO_FAINT
    # overlapping speech does not make it "too faint"
    overlap = Speech(clean=[L(0, 6000)], total_seconds=20, overlap_seconds=14)
    assert decide({A: 0.9}, agreeing(A), overlap, RULES).reason == Reason.NOT_ENOUGH_SPEECH


def test_sub_segments_matching_different_people_are_mixed_voices() -> None:
    pieces = [(4.0, {A: 0.6, C: 0.1})] * 3 + [(4.0, {A: 0.1, C: 0.6})] * 2
    d = decide({A: 0.66, C: 0.40}, pieces, enough(), RULES)
    assert (d.reason, d.consistency) == (Reason.MIXED_VOICES, 0.6)
    # pieces that match the person only weakly do not agree either
    weak = [(4.0, {A: 0.2})] * 5
    assert decide({A: 0.66}, weak, enough(), RULES).reason == Reason.MIXED_VOICES


def test_stricter_bars_for_a_person_or_a_confused_pair() -> None:
    rules = Rules(
        **{**RULES.__dict__, "threshold_for": {A: 0.8}, "margin_for": {frozenset((A, B)): 0.3}}
    )
    assert decide({A: 0.75}, agreeing(A), enough(), rules).reason == Reason.NOT_ENROLLED
    assert decide({A: 0.9, B: 0.65}, agreeing(A), enough(), rules).reason == Reason.AMBIGUOUS
    assert decide({A: 0.9, C: 0.65}, agreeing(A), enough(), rules).outcome == Outcome.SUGGESTED


def test_clean_speech_leaves_out_faint_overlapping_and_unclear_lines() -> None:
    a1, a2, a3, a4 = L(0, 5000), L(6000, 11000), L(12000, 17000), L(20000, 25000)
    b1 = L(10500, 14000)  # overlaps a2 by 500 ms and a3 by 2 s
    c1 = L(16950, 19000, source="system")  # other track: not an overlap
    labels = {x.id: "A" for x in (a1, a2, a3, a4)} | {b1.id: "B", c1.id: "C"}
    overlaps = overlapping([a1, a2, a3, a4, b1, c1], labels, lambda x: x.source)
    assert overlaps == {a2.id, a3.id, b1.id}
    levels = {a1.id: -55.0}
    speech = sort_speech(
        [a1, a2, a3, a4],
        overlaps=overlaps,
        level_of=lambda x: levels.get(x.id, -20.0),
        low_audio_dbfs=-40,
        unclear={a4.id},
    )
    assert speech.clean == []
    assert (speech.faint_seconds, speech.overlap_seconds, speech.unclear_seconds) == (5, 10, 5)

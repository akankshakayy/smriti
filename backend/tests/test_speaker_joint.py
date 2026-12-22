"""Joint speaker naming (10.66): split / merge with enrolled voices, one person per voice,
"unknown" allowed, sureness. Synthetic people and scores only."""

import itertools
import uuid

from smriti_backend.speaker_id.decision import Rules
from smriti_backend.speaker_id.joint import (
    ANOTHER_VOICE,
    PieceScore,
    Voice,
    assign,
    decide_meeting,
    hungarian,
    merge,
    split,
    whole_scores,
)

A, B, C = (uuid.UUID(int=i) for i in (1, 2, 3))
RULES = Rules(threshold=0.5, margin=0.1, min_speech=10, piece_min_score=0.4, consistency=0.6)


def voice(label: str, scores: dict, seconds: int = 40, start: int = 0, src: str = "mic") -> Voice:
    """A voice whose 4 s pieces all carry `scores`."""
    pieces = [
        PieceScore(src, start + i * 4000, start + (i + 1) * 4000, scores)
        for i in range(seconds // 4)
    ]
    return Voice(label, [(src, start, start + seconds * 1000)], pieces)


def test_hungarian_matches_brute_force() -> None:
    cost = [[4, 1, 3], [2, 0, 5], [3, 2, 2]]
    pick = hungarian(cost)
    best = min(itertools.permutations(range(3)), key=lambda p: sum(cost[i][p[i]] for i in range(3)))
    assert sum(cost[i][pick[i]] for i in range(3)) == sum(cost[i][best[i]] for i in range(3))


def test_one_person_per_voice_resolves_a_or_b() -> None:
    v1 = voice("Voice 1", {A: 0.80, B: 0.60})
    v2 = voice("Voice 2", {A: 0.75, B: 0.70}, start=100_000)
    for v in (v1, v2):
        v.whole = whole_scores(v)
    assert assign([v1, v2], RULES) == {"Voice 1": A, "Voice 2": B}


def test_unknown_is_always_allowed() -> None:
    v = voice("Voice 1", {A: 0.3, B: 0.2})
    v.whole = whole_scores(v)
    assert assign([v], RULES) == {"Voice 1": None}
    _, named, _ = decide_meeting([voice("Voice 1", {A: 0.3, B: 0.2})], RULES)
    assert named[0].sureness == "unknown" and named[0].user is None


def test_split_two_people_in_one_voice() -> None:
    a = [PieceScore("mic", i * 4000, (i + 1) * 4000, {A: 0.8, B: 0.4}) for i in range(8)]
    b = [PieceScore("mic", 40_000 + i * 4000, 40_000 + (i + 1) * 4000, {A: 0.4, B: 0.8})
         for i in range(8)]  # fmt: skip
    v = Voice("Voice 1", [("mic", 0, 32_000), ("mic", 40_000, 72_000)], a + b)
    out = split([v], RULES)
    assert len(out) == 2
    assert out[1].split_from == "Voice 1" and out[1].label == "Voice 2"
    assert out[0].turns == [("mic", 0, 32_000)] and out[1].turns == [("mic", 40_000, 72_000)]


def test_no_split_for_a_little_of_someone_else() -> None:
    a = [PieceScore("mic", i * 4000, (i + 1) * 4000, {A: 0.8, B: 0.4}) for i in range(20)]
    b = [PieceScore("mic", 90_000, 94_000, {A: 0.4, B: 0.8})]
    out = split([Voice("Voice 1", [("mic", 0, 94_000)], a + b)], RULES)
    assert len(out) == 1


def test_merge_same_person_split_by_the_diarizer() -> None:
    v1 = voice("Voice 1", {A: 0.8, B: 0.5}, seconds=60)
    v2 = voice("Voice 2", {A: 0.78, B: 0.5}, start=100_000)
    out = merge([v1, v2], RULES)
    assert [v.label for v in out] == ["Voice 1"] and out[0].merged == ["Voice 2"]


def test_never_merge_voices_talking_at_once() -> None:
    v1 = voice("Voice 1", {A: 0.8, B: 0.5}, seconds=60)
    v2 = voice("Voice 2", {A: 0.78, B: 0.5}, start=10_000)  # overlaps Voice 1
    assert len(merge([v1, v2], RULES)) == 2


def test_sureness_and_another_voice() -> None:
    sure = voice("Voice 1", {A: 0.9, B: 0.5, C: 0.4})
    close = voice("Voice 2", {B: 0.62, C: 0.58, A: 0.3}, start=200_000)
    taken = voice("Voice 3", {A: 0.7, B: 0.3, C: 0.3}, start=400_000, src="system")
    _, named, counts = decide_meeting([sure, close, taken], RULES)
    by = {n.label: n for n in named}
    assert by["Voice 1"].sureness == "sure" and by["Voice 1"].user == A
    assert by["Voice 2"].sureness == "could_be_a_or_b" and by["Voice 2"].user is None
    # Voice 3 is A's voice too but on another track while A is clearer elsewhere: merged
    # would need no overlap; it is on another track, so it is merged into Voice 1.
    assert counts["merges"] == 1


def test_another_voice_reason_when_not_mergeable() -> None:
    a1 = voice("Voice 1", {A: 0.9, B: 0.5}, seconds=60)
    a2 = voice("Voice 2", {A: 0.65, B: 0.6}, start=10_000)  # overlaps, not clearly A
    _, named, _ = decide_meeting([a1, a2], RULES)
    by = {n.label: n for n in named}
    assert by["Voice 1"].user == A
    assert by["Voice 2"].user != A
    # A is clearer in Voice 1, so Voice 2 gets B, but never "sure": it sounds more like A.
    assert by["Voice 2"].user == B and by["Voice 2"].sureness == "likely"


def test_another_voice_when_nobody_else_fits() -> None:
    a1 = voice("Voice 1", {A: 0.9}, seconds=60)
    a2 = voice("Voice 2", {A: 0.65}, start=10_000)  # overlaps Voice 1: not merged
    _, named, _ = decide_meeting([a1, a2], RULES)
    by = {n.label: n for n in named}
    assert by["Voice 2"].user is None and by["Voice 2"].reason == ANOTHER_VOICE


def test_ineligible_voice_keeps_its_reason() -> None:
    v = Voice("Voice 1", [("mic", 0, 3000)], [], eligible=False, reason="not_enough_speech")
    _, named, _ = decide_meeting([v], RULES)
    assert named[0].sureness == "unknown" and named[0].reason == "not_enough_speech"


def test_split_cuts_one_turn_holding_two_people() -> None:
    a = [PieceScore("mic", i * 4000, (i + 1) * 4000, {A: 0.8, B: 0.4}) for i in range(6)]
    b = [PieceScore("mic", 26_000 + i * 4000, 30_000 + i * 4000, {A: 0.4, B: 0.8})
         for i in range(6)]  # fmt: skip
    out = split([Voice("Voice 1", [("mic", 0, 50_000)], a + b)], RULES)
    assert [v.turns for v in out] == [[("mic", 0, 25_000)], [("mic", 25_000, 50_000)]]


def test_version_score_counts_wrong_names_on_scored_lines_only() -> None:
    from smriti_worker.key_eval import Span, version_score

    ref = [
        Span("mic", 0, 10_000, "person", f"u:{A}"),
        Span("mic", 10_000, 20_000, "guest", "n:g1"),
        Span("mic", 20_000, 30_000, "overlap", None),  # never scored
    ]
    turns = [
        {"source": "mic", "start_ms": 0, "end_ms": 10_000, "label": "Voice 1"},
        {"source": "mic", "start_ms": 10_000, "end_ms": 30_000, "label": "Voice 2"},
    ]
    speakers = [
        {"label": "Voice 1", "user_id": str(A), "sureness": "sure"},
        {"label": "Voice 2", "user_id": str(B), "sureness": "likely"},  # a guest named B
    ]
    r = version_score(ref, turns, speakers)
    assert r["named_seconds"] == 20.0 and r["wrong_seconds"] == 10.0 and r["wrong_rate"] == 0.5
    assert r["voices_named"] == 2 and r["voices_wrong"] == 1 and r["sure_voices_wrong"] == 0
    assert r["coverage"] == 1.0

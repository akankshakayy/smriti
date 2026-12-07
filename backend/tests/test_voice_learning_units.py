"""Learning from every meeting (plan 10.38), the pure parts: how a voiceprint mixes
its enrollment anchor with what meetings taught, and how the weekly recalibration
picks a threshold. Synthetic numbers only."""

import math
import uuid

import pytest

from smriti_backend.settings import Settings
from smriti_backend.speaker_id.calibration import (
    NOT_ENOUGH,
    NOT_REACHED,
    OK,
    Example,
    calibrate,
    measure,
    week_of,
)
from smriti_backend.speaker_id.decision import Outcome, Reason, Rules, Speech, decide
from smriti_backend.speaker_id.learning import combine, cosine, learned_share, meeting_weight


def settings(**over: object) -> Settings:
    base: dict[str, object] = {
        "voice_anchor_min_share": 0.5,
        "voice_learn_max_meeting_share": 0.2,
        "voice_learn_seconds_cap": 60,
        "voice_target_precision": 0.98,
        "voice_calibration_min_examples": 4,
        "voice_calibration_min_threshold": 0.4,
        "voice_calibration_max_threshold": 0.9,
        "speaker_match_margin": 0.1,
    }
    return Settings(**{**base, **over})  # type: ignore[arg-type]


def test_a_meeting_counts_by_its_clean_seconds_up_to_the_cap() -> None:
    s = settings()
    assert meeting_weight(12.0, s) == 12.0
    assert meeting_weight(3600.0, s) == 60.0  # an hour counts like a minute


def test_one_meeting_never_dominates_and_the_anchor_holds() -> None:
    s = settings()
    # One meeting: at most VOICE_LEARN_MAX_MEETING_SHARE of the voiceprint.
    assert learned_share(60, 60, s) == pytest.approx(0.2)
    # Many meetings: the learned part grows, but the enrollment stays at least half.
    assert learned_share(10 * 60, 60, s) == pytest.approx(0.5)
    # One long meeting among short ones cannot take more than its share either.
    assert learned_share(60 + 3 * 10, 60, s) == pytest.approx(0.2 * 90 / 60)


def test_combine_mixes_the_anchor_and_the_learned_mean() -> None:
    s = settings()
    anchor, meeting = [1.0, 0.0], [0.0, 1.0]
    assert combine(anchor, None, 0, 0, s) == [1.0, 0.0]
    mixed = combine(anchor, [60 * v for v in meeting], 60, 60, s)
    expected = [0.8 / math.hypot(0.8, 0.2), 0.2 / math.hypot(0.8, 0.2)]
    assert mixed == pytest.approx(expected)
    # A wrong meeting moves the voiceprint only a little: it stays close to the anchor.
    assert cosine(mixed, anchor) > 0.95


def ex(score: float, correct: bool, n: int, gap: float = 1.0) -> Example:
    return Example((uuid.UUID(int=n), "Speaker 1"), score, gap, correct, coverable=correct)


def test_calibration_picks_the_lowest_threshold_that_keeps_precision() -> None:
    items = [ex(0.9, True, 1), ex(0.8, True, 2), ex(0.7, True, 3), ex(0.55, False, 4),
             ex(0.5, True, 5)]  # fmt: skip
    result = calibrate(items, 0.5, settings())
    # 0.55 is wrong: everything up to 0.55 has precision < 98%, 0.56 and above 100%.
    assert (result.threshold, result.applied, result.note) == (0.56, True, OK)
    assert result.after.precision == 1.0
    assert result.after.coverage == 0.75  # 3 of the 4 enrolled speakers
    assert result.before.precision == 0.8  # at 0.5: 4 right of 5


def test_calibration_needs_enough_examples() -> None:
    result = calibrate([ex(0.9, True, 1)], 0.5, settings())
    assert (result.threshold, result.applied, result.note) == (0.5, False, NOT_ENOUGH)


def test_calibration_that_cannot_reach_the_target_goes_to_the_top() -> None:
    items = [ex(0.95, False, n) for n in range(4)]
    result = calibrate(items, 0.5, settings())
    assert (result.threshold, result.note) == (0.9, NOT_REACHED)


def test_the_margin_rule_is_replayed() -> None:
    items = [ex(0.9, True, 1, gap=0.05), ex(0.9, True, 2, gap=0.5)]
    assert measure(items, 0.5, 0.1).suggested == 1


def test_iso_week() -> None:
    from datetime import date

    assert week_of(date(2026, 12, 7)) == "2026-W50"


def test_learned_bars_make_suggestions_stricter_for_that_person_or_pair() -> None:
    asha, ravi = uuid.uuid4(), uuid.uuid4()
    rules = Rules(
        threshold=0.5,
        margin=0.1,
        min_speech=5,
        piece_min_score=0.3,
        consistency=0.8,
        threshold_for={asha: 0.75},
        margin_for={frozenset((asha, ravi)): 0.25},
    )
    speech = Speech(clean=[], total_seconds=20)
    speech.clean = [type("L", (), {"id": uuid.uuid4(), "start_ms": 0, "end_ms": 20_000})()]
    # 0.7 would pass the plain threshold, not Asha's learned one.
    d = decide({asha: 0.7}, [], speech, rules)
    assert (d.outcome, d.reason, d.threshold) == (Outcome.UNKNOWN, Reason.NOT_ENROLLED, 0.75)
    # Asha vs Ravi: a gap of 0.2 is no longer clear for this pair.
    d = decide({asha: 0.9, ravi: 0.7}, [], speech, rules)
    assert (d.outcome, d.reason, d.margin) == (Outcome.UNKNOWN, Reason.AMBIGUOUS, 0.25)
    # Someone else with the same gap is still suggested.
    other = uuid.uuid4()
    d = decide({other: 0.9, ravi: 0.7}, [], speech, rules)
    assert d.outcome == Outcome.SUGGESTED

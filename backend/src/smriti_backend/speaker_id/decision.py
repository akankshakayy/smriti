"""When a speaker gets a suggested name, and why not (plan 10.36). Unknown is better
than wrong: a name is suggested only when

(a) the best enrolled candidate scores at or above the threshold,
(b) it beats the second-best candidate by at least the margin,
(c) the speaker has at least SPEAKER_MATCH_MIN_SPEECH seconds of CLEAN speech (lines
    that are not low-audio, do not overlap another speaker on the same track, and are
    not unclear), and
(d) the speech is consistent: its sub-segments, matched one by one, agree on that
    person (else one label probably holds two voices).

Otherwise the speaker stays "unknown" with one reason (`Reason`), in this order:
nobody to compare with -> not enough (clean) speech or too faint -> no enrolled voice
close enough -> could be A or B -> mixed voices. Pure functions: the worker embeds the
audio, this module decides; numbers and user ids only.
"""

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol


class Reason(StrEnum):
    NOT_ENOUGH_SPEECH = "not_enough_speech"
    TOO_FAINT = "too_faint"
    NOT_ENROLLED = "not_enrolled"  # nobody enrolled to compare with, or no voice close enough
    AMBIGUOUS = "ambiguous"  # could be A or B
    MIXED_VOICES = "mixed_voices"  # sub-segments match different people: split
    ANOTHER_VOICE = "another_voice"  # 10.66 joint naming: that person fits another voice


class Outcome(StrEnum):
    SUGGESTED = "suggested"
    UNKNOWN = "unknown"


# A line overlapping another speaker's line on the same track by at least this much
# is left out (two voices at once).
OVERLAP_MS = 100


class Line(Protocol):
    id: uuid.UUID
    start_ms: int
    end_ms: int


@dataclass
class Speech:
    """One speaker's lines sorted into clean speech and what was left out (seconds)."""

    clean: list = field(default_factory=list)
    total_seconds: float = 0.0
    faint_seconds: float = 0.0
    overlap_seconds: float = 0.0
    unclear_seconds: float = 0.0

    @property
    def clean_seconds(self) -> float:
        return sum(x.end_ms - x.start_ms for x in self.clean) / 1000


def overlapping(lines: Sequence[Line], label_of: Mapping[uuid.UUID, str | None],
                source_of: Callable[[Line], object]) -> set[uuid.UUID]:  # fmt: skip
    """Lines that overlap a line of ANOTHER speaker on the same track."""
    out: set[uuid.UUID] = set()
    by_track: dict[object, list[Line]] = {}
    for line in lines:
        by_track.setdefault(source_of(line), []).append(line)
    for track in by_track.values():
        track = sorted(track, key=lambda x: x.start_ms)
        for i, a in enumerate(track):
            for b in track[i + 1 :]:
                if b.start_ms >= a.end_ms - OVERLAP_MS:
                    break
                if (
                    label_of.get(a.id) != label_of.get(b.id)
                    and min(a.end_ms, b.end_ms) - b.start_ms >= OVERLAP_MS
                ):
                    out.update((a.id, b.id))
    return out


def sort_speech(
    lines: Sequence[Line],
    *,
    overlaps: set[uuid.UUID],
    level_of: Callable[[Line], float | None],
    low_audio_dbfs: float,
    unclear: set[uuid.UUID] | None = None,
) -> Speech:
    """One speaker's lines: clean ones, and the seconds left out by reason (a line
    left out for several reasons counts once, in this order: unclear, faint, overlap)."""
    out = Speech()
    for line in lines:
        seconds = (line.end_ms - line.start_ms) / 1000
        out.total_seconds += seconds
        level = level_of(line)
        if unclear and line.id in unclear:
            out.unclear_seconds += seconds
        elif level is not None and level < low_audio_dbfs:
            out.faint_seconds += seconds
        elif line.id in overlaps:
            out.overlap_seconds += seconds
        else:
            out.clean.append(line)
    out.clean.sort(key=lambda x: x.start_ms)
    return out


@dataclass(frozen=True)
class Rules:
    threshold: float
    margin: float
    min_speech: float
    piece_min_score: float
    consistency: float
    # 10.38: stricter bars learned from wrong suggestions.
    threshold_for: Mapping[uuid.UUID, float] = field(default_factory=dict)
    margin_for: Mapping[frozenset[uuid.UUID], float] = field(default_factory=dict)

    def threshold_of(self, user: uuid.UUID) -> float:
        return max(self.threshold, self.threshold_for.get(user, 0.0))

    def margin_between(self, a: uuid.UUID, b: uuid.UUID) -> float:
        return max(self.margin, self.margin_for.get(frozenset((a, b)), 0.0))


@dataclass
class Decision:
    outcome: Outcome
    reason: Reason | None = None
    best_user: uuid.UUID | None = None
    best_score: float | None = None
    second_user: uuid.UUID | None = None
    second_score: float | None = None
    consistency: float | None = None
    threshold: float | None = None
    margin: float | None = None


def too_little(speech: Speech, rules: Rules) -> Decision | None:
    """Not enough clean speech: too faint when the faint lines would have been enough."""
    if speech.clean_seconds >= rules.min_speech:
        return None
    faint = speech.faint_seconds > 0 and speech.clean_seconds + speech.faint_seconds >= (
        rules.min_speech
    )
    return Decision(Outcome.UNKNOWN, Reason.TOO_FAINT if faint else Reason.NOT_ENOUGH_SPEECH)


def decide(
    scores: Mapping[uuid.UUID, float],
    pieces: Sequence[tuple[float, Mapping[uuid.UUID, float]]],
    speech: Speech,
    rules: Rules,
) -> Decision:
    """`scores`: each candidate's score for all the clean speech; `pieces`: (seconds,
    scores) per sub-segment. Candidates already rejected for this speaker are left
    out by the caller."""
    if not scores:
        return Decision(Outcome.UNKNOWN, Reason.NOT_ENROLLED)
    early = too_little(speech, rules)
    if early is not None:
        return early
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    best, best_score = ranked[0]
    second, second_score = ranked[1] if len(ranked) > 1 else (None, None)
    threshold = rules.threshold_of(best)
    margin = rules.margin_between(best, second) if second else rules.margin
    out = Decision(
        Outcome.UNKNOWN,
        best_user=best,
        best_score=round(best_score, 4),
        second_user=second,
        second_score=round(second_score, 4) if second_score is not None else None,
        threshold=round(threshold, 4),
        margin=round(margin, 4),
    )
    if best_score < threshold:
        out.reason = Reason.NOT_ENROLLED
        return out
    if second_score is not None and best_score - second_score < margin:
        out.reason = Reason.AMBIGUOUS
        return out
    total = sum(seconds for seconds, _ in pieces)
    if total > 0:
        agree = 0.0
        for seconds, piece in pieces:
            if not piece:
                continue
            top, top_score = max(piece.items(), key=lambda kv: kv[1])
            if top == best and top_score >= rules.piece_min_score:
                agree += seconds
        out.consistency = round(agree / total, 4)
        if out.consistency < rules.consistency:
            out.reason = Reason.MIXED_VOICES
            return out
    out.outcome = Outcome.SUGGESTED
    return out

"""Joint speaker naming for a whole meeting (plan 10.66). Pure functions, numbers and user
ids only: the worker embeds the audio, this module decides.

Per-voice matching (`decision.decide`) looks at one voice at a time, so two voices can
both "be" the same person and a voice close to two people stays "could be A or B" even
when one of them clearly belongs to another voice. Here the meeting is decided as a
whole:

1. **Separation with enrolled voices.**
   - *Split*: a voice whose confident pieces (sub-segments clearly matching one enrolled
     person) fall into two different people, each with enough speech and a fair share,
     is two people merged by the diarizer: its turns are divided between them.
   - *Merge*: two voices that both clearly match the same person (above the threshold
     and ahead of everyone else by the margin, never talking at the same time on the
     same track) are one person split by the diarizer.
2. **Joint assignment.** One person is given to at most one voice and every voice gets
   at most one person, or none ("unknown" is always allowed): the assignment with the
   highest total score, where a person counts only at or above their threshold
   (Hungarian algorithm over voices x (people + one "unknown" per voice)).
3. **Sureness.** A named voice's competitors are only the people *not* given to another
   voice: "sure" well above the bar and far ahead, "likely" above it, "could be A or B"
   when a free competitor is within the margin; a voice whose best person was given to
   a voice that matches them better stays unknown (`another_voice`).

Nobody is ever forced onto a voice; a name stays a suggestion for a person to confirm.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from smriti_backend.speaker_id.decision import Rules

SPLIT_MIN_SECONDS = 20.0  # each person's confident speech inside one voice to split it
SPLIT_MIN_SHARE = 0.25  # ... and their share of that voice's confident speech
SPLIT_COVER = 0.8  # the two people together hold this share of the confident speech
SURE_LEAD = 0.1
OVERLAP_MS = 500  # two voices talking at once for longer than this are never merged
ANOTHER_VOICE = "another_voice"
UNKNOWN = "unknown"


@dataclass
class PieceScore:
    """A sub-segment of a voice's clean speech and its scores against enrolled people."""

    source: str
    start_ms: int
    end_ms: int
    scores: Mapping[uuid.UUID, float]

    @property
    def seconds(self) -> float:
        return (self.end_ms - self.start_ms) / 1000


@dataclass
class Voice:
    label: str
    turns: list[tuple[str, int, int]]  # (source, start_ms, end_ms)
    pieces: list[PieceScore]
    eligible: bool = True  # enough clean, loud speech (else it stays unknown with `reason`)
    reason: str | None = None
    whole: dict[uuid.UUID, float] = field(default_factory=dict)  # filled by `whole_scores`
    split_from: str | None = None
    merged: list[str] = field(default_factory=list)

    @property
    def clean_seconds(self) -> float:
        return sum(p.seconds for p in self.pieces)


@dataclass
class Named:
    label: str
    sureness: str  # sure | likely | could_be_a_or_b | unknown
    reason: str | None
    user: uuid.UUID | None  # suggested person (sure / likely only)
    best_user: uuid.UUID | None
    best_score: float | None
    second_user: uuid.UUID | None
    second_score: float | None
    threshold: float | None
    margin: float | None
    consistency: float | None


def whole_scores(v: Voice) -> dict[uuid.UUID, float]:
    """The voice's score per person: its pieces' scores weighted by their seconds."""
    total = v.clean_seconds
    if total <= 0:
        return {}
    acc: dict[uuid.UUID, float] = defaultdict(float)
    for p in v.pieces:
        for u, s in p.scores.items():
            acc[u] += s * p.seconds
    return {u: s / total for u, s in acc.items()}


def confident(p: PieceScore, rules: Rules) -> uuid.UUID | None:
    """The person a piece clearly matches, if any."""
    if not p.scores:
        return None
    ranked = sorted(p.scores.items(), key=lambda kv: -kv[1])
    best, s = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else -1.0
    if s >= rules.threshold_of(best) and s - second >= rules.margin:
        return best
    return None


def _next_label(voices: Sequence[Voice]) -> str:
    return f"Voice {max(int(v.label.split()[-1]) for v in voices) + 1}"


def _cut(
    v: Voice, turn: tuple[str, int, int], a: uuid.UUID, b: uuid.UUID, rules: Rules
) -> list[tuple[tuple[str, int, int], uuid.UUID]]:
    """A turn of a voice being split, cut where its confident pieces change from one of
    the two people to the other (halfway between them); a turn with no confident piece
    stays whole with the larger part (`a`)."""
    src, s, e = turn
    marks = sorted(
        (p.start_ms, p.end_ms, who)
        for p in v.pieces
        if p.source == src and p.start_ms < e and p.end_ms > s
        and (who := confident(p, rules)) in (a, b)
    )  # fmt: skip
    if not marks:
        return [(turn, a)]
    out: list[tuple[tuple[str, int, int], uuid.UUID]] = []
    start = s
    for prev, nxt in zip(marks, marks[1:], strict=False):
        if nxt[2] != prev[2]:
            cut = min(e, max(start, (prev[1] + nxt[0]) // 2))
            if cut > start:
                out.append(((src, start, cut), prev[2]))
            start = cut
    if e > start:
        out.append(((src, start, e), marks[-1][2]))
    return out


def split(voices: list[Voice], rules: Rules) -> list[Voice]:
    """Divide voices whose confident pieces belong to two different people."""
    out: list[Voice] = []
    for v in voices:
        out.append(v)
        if not v.eligible:
            continue
        by: dict[uuid.UUID, float] = defaultdict(float)
        for p in v.pieces:
            u = confident(p, rules)
            if u is not None:
                by[u] += p.seconds
        total = sum(by.values())
        top = sorted(by.items(), key=lambda kv: -kv[1])[:2]
        if len(top) < 2 or total <= 0:
            continue
        (a, sa), (b, sb) = top
        if (
            sb < SPLIT_MIN_SECONDS
            or sb / total < SPLIT_MIN_SHARE
            or (sa + sb) / total < SPLIT_COVER
        ):
            continue

        cuts = [part for t in v.turns for part in _cut(v, t, a, b, rules)]
        theirs = [span for span, who in cuts if who == b]
        if not theirs:
            continue

        def inside(p: PieceScore, spans: list[tuple[str, int, int]] = theirs) -> bool:
            mid = (p.start_ms + p.end_ms) // 2
            return any(src == p.source and s <= mid < e for src, s, e in spans)

        new = Voice(
            label=_next_label(out + voices),
            turns=theirs,
            pieces=[p for p in v.pieces if inside(p)],
            split_from=v.label,
        )
        v.turns = [span for span, who in cuts if who != b]
        keep = {id(p) for p in new.pieces}
        v.pieces = [p for p in v.pieces if id(p) not in keep]
        out.append(new)
    return out


def _talk_together_ms(a: Voice, b: Voice) -> int:
    total = 0
    for sa, s1, e1 in a.turns:
        for sb, s2, e2 in b.turns:
            if sa == sb:
                total += max(0, min(e1, e2) - max(s1, s2))
    return total


def clear_person(v: Voice, rules: Rules) -> uuid.UUID | None:
    if not v.eligible or not v.whole:
        return None
    ranked = sorted(v.whole.items(), key=lambda kv: -kv[1])
    best, s = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else -1.0
    if s >= rules.threshold_of(best) and s - second >= rules.margin:
        return best
    return None


def merge(voices: list[Voice], rules: Rules) -> list[Voice]:
    """Join voices that clearly are the same person and never talk at the same time."""
    for v in voices:
        v.whole = whole_scores(v)
    changed = True
    while changed:
        changed = False
        by: dict[uuid.UUID, list[Voice]] = defaultdict(list)
        for v in voices:
            u = clear_person(v, rules)
            if u is not None:
                by[u].append(v)
        for group in by.values():
            if len(group) < 2:
                continue
            group.sort(key=lambda x: -x.clean_seconds)
            keep, other = group[0], group[1]
            if _talk_together_ms(keep, other) > OVERLAP_MS:
                continue
            keep.turns = sorted(keep.turns + other.turns, key=lambda t: (t[1], t[0]))
            keep.pieces = keep.pieces + other.pieces
            keep.merged.append(other.label)
            keep.whole = whole_scores(keep)
            voices = [x for x in voices if x is not other]
            changed = True
            break
    return voices


def hungarian(cost: list[list[float]]) -> list[int]:
    """Minimum-cost assignment for a square matrix: row i -> column result[i]."""
    n = len(cost)
    inf = float("inf")
    u, v = [0.0] * (n + 1), [0.0] * (n + 1)
    p, way = [0] * (n + 1), [0] * (n + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [inf] * (n + 1)
        used = [False] * (n + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], inf, 0
            for j in range(1, n + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(n + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    out = [0] * n
    for j in range(1, n + 1):
        if p[j]:
            out[p[j] - 1] = j - 1
    return out


def assign(voices: Sequence[Voice], rules: Rules) -> dict[str, uuid.UUID | None]:
    """label -> person (or None): one person per voice at most and the other way round,
    the highest total score; a person counts for a voice only at or above their
    threshold, and "unknown" is always possible."""
    people = sorted({u for v in voices for u in v.whole}, key=str)
    n_v, n_p = len(voices), len(people)
    size = n_v + n_p
    big = 1e6
    cost = [[0.0] * size for _ in range(size)]
    for i, v in enumerate(voices):
        for j, u in enumerate(people):
            s = v.whole.get(u)
            ok = v.eligible and s is not None and s >= rules.threshold_of(u)
            cost[i][j] = -s if ok and s is not None else big
        for k in range(n_v):  # each voice has its own "unknown" column (cost 0)
            cost[i][n_p + k] = 0.0 if k == i else big
    # Rows for the people's own "nobody" choice: free to any person column or unknown.
    for r in range(n_v, size):
        for j in range(size):
            cost[r][j] = 0.0
    pick = hungarian(cost)
    out: dict[str, uuid.UUID | None] = {}
    for i, v in enumerate(voices):
        j = pick[i]
        out[v.label] = people[j] if j < n_p and cost[i][j] < big else None
    return out


def decide_meeting(
    voices: list[Voice], rules: Rules, sure_lead: float = SURE_LEAD, *, separate: bool = True
) -> tuple[list[Voice], list[Named], dict[str, int]]:
    """Split, merge, assign and judge. Returns the voices after separation, one `Named`
    per voice and counts of splits and merges. `separate=False` (a meeting's current,
    person-edited speakers): names only, no split or merge; each voice's `whole` and
    pieces are given by the caller."""
    before = len(voices)
    splits = merges = 0
    if separate:
        voices = split(voices, rules)
        splits = len(voices) - before
        voices = merge(voices, rules)
        merges = before + splits - len(voices)
    else:
        for v in voices:
            v.whole = v.whole or whole_scores(v)
    chosen = assign(voices, rules)
    taken = {u: label for label, u in chosen.items() if u is not None}
    named: list[Named] = []
    for v in voices:
        ranked = sorted(v.whole.items(), key=lambda kv: -kv[1])
        best_user, best_score = ranked[0] if ranked else (None, None)
        if not v.eligible:
            named.append(Named(v.label, UNKNOWN, v.reason or "not_enough_speech", None,
                               best_user, best_score, None, None, None, None, None))  # fmt: skip
            continue
        if not ranked:
            named.append(Named(v.label, UNKNOWN, "not_enrolled", None, None, None,
                               None, None, None, None, None))  # fmt: skip
            continue
        person = chosen.get(v.label)
        if person is None:
            mine = best_user
            if (
                mine is not None
                and best_score is not None
                and best_score >= rules.threshold_of(mine)
                and taken.get(mine) not in (None, v.label)
            ):
                reason = ANOTHER_VOICE
            else:
                reason = "not_enrolled"
            second = ranked[1] if len(ranked) > 1 else (None, None)
            named.append(
                Named(
                    v.label,
                    UNKNOWN,
                    reason,
                    None,
                    best_user,
                    _r(best_score),
                    second[0],
                    _r(second[1]),
                    rules.threshold,
                    rules.margin,
                    None,
                )  # fmt: skip
            )
            continue
        score = v.whole[person]
        free = [(u, s) for u, s in ranked if u != person and taken.get(u) in (None, v.label)]
        competitor, comp_score = free[0] if free else (None, None)
        threshold = rules.threshold_of(person)
        margin = rules.margin_between(person, competitor) if competitor else rules.margin
        # A piece agrees when the person is its best among the people still free for
        # this voice (others went to voices they fit better) and scores well enough.
        free_people = {person} | {u for u, _ in free}
        agree = 0.0
        for p in v.pieces:
            options = {u: x for u, x in p.scores.items() if u in free_people}
            top = max(options, key=lambda k: options[k]) if options else None
            if top == person and options[person] >= rules.piece_min_score:
                agree += p.seconds
        consistency = agree / v.clean_seconds if v.clean_seconds else None
        gap = score - (comp_score if comp_score is not None else -1.0)
        if gap < margin:
            sureness, reason, user = "could_be_a_or_b", "ambiguous", None
        elif consistency is not None and consistency < rules.consistency:
            sureness, reason, user = UNKNOWN, "mixed_voices", None
        elif score - threshold >= sure_lead and gap >= 2 * margin and ranked[0][0] == person:
            sureness, reason, user = "sure", None, person
        else:
            sureness, reason, user = "likely", None, person
        named.append(Named(v.label, sureness, reason, user, person, _r(score), competitor,
                           _r(comp_score), _r(threshold), _r(margin), _r(consistency)))  # fmt: skip
    return voices, named, {"splits": splits, "merges": merges}


def _r(x: float | None) -> float | None:
    return round(x, 4) if x is not None else None

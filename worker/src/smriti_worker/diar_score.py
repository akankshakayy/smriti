"""Speaker separation scored against a meeting's corrected lines (plan 10.49).

Pure functions, numbers only. The reference is each line's speaker as people corrected
it (moves, merges, splits; two labels confirmed as the same enrolled person are one
person). A hypothesis is either each line's diarized label (what the meeting got) or a
list of turns from any diarizer, scored on the same lines.

Scoring is frame-based (FRAME_MS) over the time covered by reference lines, in the
spirit of the diarization error rate: in every frame, with R the reference people
speaking and H the hypothesis speakers (mapped one-to-one to people, biggest overlaps
first):

- missed (by the diarizer) = max(0, |R| - |H|): a line with no diarizer speaker;
- false (inside lines)      = max(0, |H| - |R|): more diarizer speakers than people;
- confusion                 = min(|R|, |H|) - correct.

Speech the transcript has no line for, and lines over silence, are measured apart
against voice activity detection (`speech_vs_lines`): there is no human time-level
reference, only corrected lines.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

FRAME_MS = 100
SHORT_TURN_MS = 2000
# A speaker "holds" a person when that person has at least this share of its speech and
# MIN_PART_SECONDS of it (so a stray line does not count as a second person).
PART_SHARE = 0.1
MIN_PART_SECONDS = 15.0
TURN_GAP_MS = 1000


@dataclass(frozen=True)
class RefLine:
    source: str
    start_ms: int
    end_ms: int
    person: str  # the reference speaker (a person key or a corrected label)
    hyp: str | None  # the diarized label of the line, as the pipeline gave it
    moved: bool = False  # the line's speaker was corrected by a person


@dataclass(frozen=True)
class Turn:
    source: str
    start_ms: int
    end_ms: int
    speaker: str


def _frames(start_ms: int, end_ms: int) -> range:
    return range(start_ms // FRAME_MS, max(start_ms // FRAME_MS + 1, end_ms // FRAME_MS))


def _hyp_frames(
    lines: Sequence[RefLine], turns: Sequence[Turn] | None
) -> dict[tuple[str, int], set[str]]:
    out: dict[tuple[str, int], set[str]] = defaultdict(set)
    if turns is None:
        for x in lines:
            if x.hyp is None:
                continue
            for f in _frames(x.start_ms, x.end_ms):
                out[(x.source, f)].add(f"{x.source}:{x.hyp}")
        return out
    for t in turns:
        for f in _frames(t.start_ms, t.end_ms):
            out[(t.source, f)].add(f"{t.source}:{t.speaker}")
    return out


def _ref_frames(lines: Sequence[RefLine]) -> dict[tuple[str, int], set[str]]:
    out: dict[tuple[str, int], set[str]] = defaultdict(set)
    for x in lines:
        for f in _frames(x.start_ms, x.end_ms):
            out[(x.source, f)].add(x.person)
    return out


def greedy_map(co: Counter[tuple[str, str]]) -> dict[str, str]:
    """{hyp speaker: person}, one-to-one, biggest shared time first."""
    out: dict[str, str] = {}
    taken: set[str] = set()
    for (h, p), _ in co.most_common():
        if h in out or p in taken:
            continue
        out[h] = p
        taken.add(p)
    return out


def ref_turns(lines: Sequence[RefLine]) -> list[tuple[str, int, int, str]]:
    """Consecutive lines of one person on one track (gaps under TURN_GAP_MS) as turns."""
    out: list[tuple[str, int, int, str]] = []
    by_source: dict[str, list[RefLine]] = defaultdict(list)
    for x in lines:
        by_source[x.source].append(x)
    for source, xs in by_source.items():
        cur: list[Any] | None = None
        for x in sorted(xs, key=lambda y: (y.start_ms, y.end_ms)):
            if cur and cur[3] == x.person and x.start_ms - cur[2] < TURN_GAP_MS:
                cur[2] = max(cur[2], x.end_ms)
                continue
            if cur:
                out.append((cur[0], cur[1], cur[2], cur[3]))
            cur = [source, x.start_ms, x.end_ms, x.person]
        if cur:
            out.append((cur[0], cur[1], cur[2], cur[3]))
    return out


def _rate(err: float, total: float) -> float | None:
    return round(err / total, 4) if total else None


def score(lines: Sequence[RefLine], turns: Sequence[Turn] | None = None) -> dict[str, Any]:
    """Every 10.49 number for one hypothesis on one meeting's lines."""
    ref = _ref_frames(lines)
    hyp = _hyp_frames(lines, turns)
    co: Counter[tuple[str, str]] = Counter()
    for key, people in ref.items():
        for h in hyp.get(key, ()):
            for p in people:
                co[(h, p)] += 1
    mapping = greedy_map(co)
    short: set[tuple[str, int]] = set()
    for source, start, end, _ in ref_turns(lines):
        if end - start < SHORT_TURN_MS:
            short.update((source, f) for f in _frames(start, end))
    totals = Counter()
    groups = {"all": Counter(), "short_turns": Counter(), "long_turns": Counter(),
              "overlap": Counter(), "single": Counter()}  # fmt: skip
    per_person: dict[str, Counter] = defaultdict(Counter)
    for key, people in ref.items():
        hs = hyp.get(key, set())
        mapped = {mapping.get(h) for h in hs}
        correct = len(people & mapped)
        miss = max(0, len(people) - len(hs))
        false = max(0, len(hs) - len(people))
        conf = min(len(people), len(hs)) - correct
        row = Counter(frames=1, ref=len(people), miss=miss, false=false, conf=conf)
        names = ["all", "short_turns" if key in short else "long_turns",
                 "overlap" if len(people) > 1 else "single"]  # fmt: skip
        for g in names:
            groups[g].update(row)
        for p in people:
            per_person[p]["frames"] += 1
            per_person[p]["correct"] += 1 if p in mapped else 0
    # Outside every line: diarizer speech the transcript has no line for.
    outside = sum(1 for key in hyp if key not in ref)
    totals.update(groups["all"])

    def parts(g: Counter) -> dict[str, Any]:
        r = g["ref"]
        return {
            "seconds": round(g["frames"] * FRAME_MS / 1000, 1),
            "error_rate": _rate(g["miss"] + g["false"] + g["conf"], r),
            "missed": _rate(g["miss"], r),
            "false": _rate(g["false"], r),
            "confusion": _rate(g["conf"], r),
        }

    # Who is in which speaker (by time), for split people and speakers holding two.
    hyp_people: dict[str, Counter] = defaultdict(Counter)
    for (h, p), n in co.items():
        hyp_people[h][p] += n
    person_hyps: dict[str, Counter] = defaultdict(Counter)
    for (h, p), n in co.items():
        person_hyps[p][h] += n

    def holders(c: Counter) -> int:
        total = sum(c.values())
        if not total:
            return 0
        return sum(
            1
            for n in c.values()
            if n / total >= PART_SHARE and n * FRAME_MS / 1000 >= MIN_PART_SECONDS
        )

    two_people = [h for h, c in hyp_people.items() if holders(c) >= 2]
    split = [p for p, c in person_hyps.items() if holders(c) >= 2]
    hyp_speakers = {h for hs in hyp.values() for h in hs}
    people = {p for ps in ref.values() for p in ps}
    persons_out = []
    for i, (p, c) in enumerate(sorted(per_person.items(), key=lambda kv: -kv[1]["frames"])):
        hs = person_hyps.get(p, Counter())
        total = sum(hs.values())
        main = hs.most_common(1)[0][1] / total if total else 0.0
        persons_out.append(
            {
                "person": i + 1,  # by speech, largest first (no names)
                "seconds": round(c["frames"] * FRAME_MS / 1000, 1),
                "correct": _rate(c["correct"], c["frames"]),
                "speakers": holders(hs),
                "main_speaker_share": round(main, 3),
                "kind": p.split(":", 1)[0],  # u = enrolled, n = not enrolled, l = unnamed
            }
        )
    speakers_out = []
    for c in sorted(hyp_people.values(), key=lambda v: -sum(v.values())):
        total = sum(c.values())
        speakers_out.append(
            {
                "seconds": round(total * FRAME_MS / 1000, 1),
                "people": holders(c),
                "main_person_share": round(c.most_common(1)[0][1] / total, 3) if total else None,
            }
        )
    moved = [x for x in lines if x.moved]
    return {
        **parts(totals),
        "short_turns": parts(groups["short_turns"]),
        "long_turns": parts(groups["long_turns"]),
        "overlap": parts(groups["overlap"]),
        "outside_lines_seconds": round(outside * FRAME_MS / 1000, 1),
        "people": len(people),
        "speakers": len(hyp_speakers),
        "count_error": len(hyp_speakers) - len(people),
        "speakers_holding_two_or_more": len(two_people),
        "people_split": len(split),
        "per_person": persons_out,
        "per_speaker": speakers_out,
        "corrected_lines": len(moved),
        "corrected_seconds": round(sum((x.end_ms - x.start_ms) for x in moved) / 1000, 1),
        "lines": len(lines),
    }


def interval_union(spans: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for s, e in sorted(spans):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def _length(spans: Sequence[tuple[int, int]]) -> int:
    return sum(e - s for s, e in spans)


def _intersect(a: Sequence[tuple[int, int]], b: Sequence[tuple[int, int]]) -> int:
    i = j = total = 0
    while i < len(a) and j < len(b):
        s, e = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if e > s:
            total += e - s
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return total


def speech_vs_lines(
    speech: Sequence[tuple[int, int]], lines: Sequence[tuple[int, int]]
) -> dict[str, Any]:
    """Voice activity (detected speech) against the transcript's lines on one track:
    speech with no line (missed by the transcript) and lines over no speech (false)."""
    sp, ln = interval_union(speech), interval_union(lines)
    both = _intersect(sp, ln)
    s_len, l_len = _length(sp), _length(ln)
    return {
        "speech_seconds": round(s_len / 1000, 1),
        "line_seconds": round(l_len / 1000, 1),
        "missed_speech_seconds": round((s_len - both) / 1000, 1),
        "missed_speech": _rate(s_len - both, s_len),
        "false_speech_seconds": round((l_len - both) / 1000, 1),
        "false_speech": _rate(l_len - both, l_len),
    }

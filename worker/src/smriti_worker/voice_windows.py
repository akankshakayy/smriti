"""Separating speakers with the voiceprints of enrolled people (plan 10.75). Pure
functions over int16 16 kHz samples; the embedding functions are handed in.

A room's voices blur into one cluster, but a short window compared with a person's own
voiceprint still tells them apart. So:

1. windows of `window_ms` slide over the speech and are scored against every enrolled
   voiceprint; each moment's score is the mean of the windows covering it;
2. a moment belongs to an enrolled person only when they **clearly** pass: at or above
   `threshold` and `margin` ahead of everyone else. Very short islands are dropped, and a
   short gap between two stretches of the same person is theirs;
3. everything else is left to clustering: its pieces are clustered with the separation
   model, and a cluster joins an enrolled person's voice only when it sounds like the
   speech already given to them, else it is a voice of its own (a guest).

Voices come out as anonymous numbers. `people` says which number the voiceprints gave to
whom, for the matching step; nobody is named here."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from smriti_worker.live import Piece, cluster_pieces
from smriti_worker.loudness import FULL_SCALE, PEAK_LIMIT

SAMPLE_RATE = 16_000
PER_MS = SAMPLE_RATE // 1000
FRAME_MS = 100
Embed = Callable[[np.ndarray], Sequence[float] | None]
Spans = Sequence[tuple[int, int]]  # ms


@dataclass(frozen=True)
class Options:
    window_ms: int = 2000
    hop_ms: int = 500
    threshold: float = 0.5
    margin: float = 0.1
    # Scores are averaged over this long around each moment, never across a speaker
    # change another diarizer heard (`cuts`); 0: not at all.
    smooth_ms: int = 0
    min_island_ms: int = 700  # a shorter stretch of one person is not believed
    bridge_ms: int = 1500  # an undecided gap inside one person's speech is theirs
    rest_piece_ms: int = 8000  # longest undecided piece embedded at once
    cluster_threshold: float = 0.5


@dataclass(frozen=True)
class Window:
    start_ms: int
    end_ms: int
    scores: Mapping[uuid.UUID, float]


def unit(v: Sequence[float]) -> np.ndarray:
    x = np.asarray(v, dtype=np.float64)
    return x / (np.linalg.norm(x) or 1.0)


def even_loudness(
    pcm: np.ndarray, spans: Spans, target_dbfs: float = -20.0, max_gain_db: float = 24.0
) -> np.ndarray:
    """Each speech stretch brought up to `target_dbfs` (never down, at most
    `max_gain_db`), so a quiet speaker is as loud as the others; the gain moves smoothly
    and what is outside the stretches is left as it was."""
    if not len(pcm) or not spans:
        return pcm
    size = 400 * PER_MS
    x = pcm.astype(np.float32) / FULL_SCALE
    gain = np.zeros(len(x) // size + 2, dtype=np.float32)  # dB per 400 ms
    for start, end in spans:
        a, b = start * PER_MS, min(end * PER_MS, len(x))
        if b - a < SAMPLE_RATE // 10:
            continue
        # The loudness around each moment (2 s), inside this stretch only.
        for i in range(a // size, (b - 1) // size + 1):
            mid = min(max(i * size + size // 2, a), b)
            part = x[max(a, mid - SAMPLE_RATE) : min(b, mid + SAMPLE_RATE)]
            level = 10 * np.log10(float(np.mean(part * part)) + 1e-10)
            gain[i] = np.clip(target_dbfs - level, 0.0, max_gain_db)
    at = (np.arange(len(gain)) + 0.5) * size
    curve = np.interp(np.arange(len(x)), at, gain)
    y = x * 10 ** (curve / 20)
    peak = float(np.max(np.abs(y))) or 1.0
    if peak > PEAK_LIMIT:  # soft limit: only the peaks are pressed down
        y = np.where(np.abs(y) > PEAK_LIMIT, np.sign(y) * PEAK_LIMIT, y)
    return (y * FULL_SCALE).astype(np.int16)


def score_windows(
    pcm: np.ndarray,
    speech: Spans,
    prints: Mapping[uuid.UUID, Sequence[float]],
    embed: Embed,
    window_ms: int,
    hop_ms: int,
) -> list[Window]:
    """Windows over each speech stretch (a stretch shorter than a window is one window)."""
    people = list(prints)
    matrix = np.stack([unit(prints[p]) for p in people]) if people else None
    out: list[Window] = []
    if matrix is None:
        return out
    for start, end in speech:
        starts = list(range(start, max(start, end - window_ms) + 1, hop_ms))
        if starts[-1] + window_ms < end:
            starts.append(end - window_ms)
        for s in starts:
            e = min(end, s + window_ms)
            if e - s < 400:
                continue
            v = embed(pcm[s * PER_MS : e * PER_MS])
            if v is not None:
                got = matrix @ unit(v)
                out.append(Window(s, e, dict(zip(people, map(float, got), strict=True))))
    return out


def smooth(mean: np.ndarray, count: np.ndarray, cuts: Sequence[int], width: int) -> np.ndarray:
    """A moving average of the scored frames, inside the stretches between `cuts`."""
    out = mean.copy()
    edges = sorted({0, len(mean), *(c for c in cuts if 0 < c < len(mean))})
    for a, b in zip(edges, edges[1:], strict=False):
        w = (count[a:b] > 0).astype(np.float64)
        total = np.vstack([np.zeros(mean.shape[1]), np.cumsum(mean[a:b] * w[:, None], axis=0)])
        seen = np.concatenate([[0.0], np.cumsum(w)])
        at = np.arange(b - a)
        lo, hi = np.maximum(at - width // 2, 0), np.minimum(at + width // 2 + 1, b - a)
        n = np.maximum(seen[hi] - seen[lo], 1.0)
        out[a:b] = (total[hi] - total[lo]) / n[:, None]
    return out


def clear_people(
    windows: Sequence[Window],
    speech: Spans,
    length_ms: int,
    o: Options,
    cuts: Sequence[int] = (),
) -> tuple[np.ndarray, list[uuid.UUID]]:
    """Per frame: an index into the people, or -1 (speech nobody clearly has) or -2 (no
    speech)."""
    n = length_ms // FRAME_MS + 1
    frames = np.full(n, -2, dtype=np.int64)
    for s, e in speech:
        frames[s // FRAME_MS : max(s // FRAME_MS + 1, e // FRAME_MS)] = -1
    people = list(windows[0].scores) if windows else []
    if not people:
        return frames, people
    total, count = np.zeros((n, len(people))), np.zeros(n)
    for w in windows:
        a, b = w.start_ms // FRAME_MS, max(w.start_ms // FRAME_MS + 1, w.end_ms // FRAME_MS)
        total[a:b] += [w.scores[p] for p in people]
        count[a:b] += 1
    mean = total / np.maximum(count, 1)[:, None]
    if o.smooth_ms:
        mean = smooth(mean, count, [c // FRAME_MS for c in cuts], o.smooth_ms // FRAME_MS)
    order = np.sort(mean, axis=1)
    best = order[:, -1]
    lead = best - order[:, -2] if len(people) > 1 else np.full(n, np.inf)
    sure = (count > 0) & (best >= o.threshold) & (lead >= o.margin) & (frames == -1)
    frames[sure] = mean.argmax(axis=1)[sure]
    return tidy(frames, o), people


def runs(frames: np.ndarray) -> list[tuple[int, int, int]]:
    """(first frame, end frame, value) of each stretch of equal values."""
    if not len(frames):
        return []
    cut = np.flatnonzero(np.diff(frames)) + 1
    edges = [0, *cut.tolist(), len(frames)]
    return [(a, b, int(frames[a])) for a, b in zip(edges, edges[1:], strict=False)]


def tidy(frames: np.ndarray, o: Options) -> np.ndarray:
    out = frames.copy()
    for a, b, who in runs(out):
        if who >= 0 and (b - a) * FRAME_MS < o.min_island_ms:
            out[a:b] = -1
    # An undecided gap (speech or a breath) inside one person's speech.
    known = [(a, b, who) for a, b, who in runs(out) if who >= 0]
    for (_, end, who), (start, _, nxt) in zip(known, known[1:], strict=False):
        if who == nxt and (start - end) * FRAME_MS <= o.bridge_ms:
            gap = out[end:start]
            gap[gap == -1] = who
    return out


def separate(
    pcm: np.ndarray,
    speech: Spans,
    windows: Sequence[Window],
    embed_voice: Embed,
    o: Options,
    cuts: Sequence[int] = (),
) -> tuple[list[tuple[int, int, int]], dict[int, uuid.UUID]]:
    """[(start_ms, end_ms, voice number)] and which numbers the voiceprints gave to whom.
    `cuts`: moments where another diarizer heard the speaker change (ms); an undecided
    stretch is cut there before it is clustered."""
    length = len(pcm) // PER_MS
    frames, people = clear_people(windows, speech, length, o, cuts)
    turns: list[tuple[int, int, int]] = []
    rest: list[tuple[int, int]] = []
    marks = sorted(cuts)
    for a, b, who in runs(frames):
        s, e = a * FRAME_MS, min(b * FRAME_MS, length)
        if who >= 0:
            turns.append((s, e, who))
        elif who == -1:
            at = [s, *[m for m in marks if s + 300 < m < e - 300], e]
            for x, y in zip(at, at[1:], strict=False):
                step = max(1, -(-(y - x) // o.rest_piece_ms))
                size = (y - x) / step
                rest += [(int(x + i * size), int(x + (i + 1) * size)) for i in range(step)]

    def voice(s: int, e: int) -> list[float] | None:
        got = embed_voice(pcm[s * PER_MS : e * PER_MS])
        return list(got) if got is not None else None

    # What each person's own clear speech sounds like to the separation model.
    centre: dict[int, np.ndarray] = {}
    for who in sorted({w for *_, w in turns}):
        own = sorted((t for t in turns if t[2] == who), key=lambda t: t[0] - t[1])[:20]
        got = [(voice(s, min(e, s + 10_000)), e - s) for s, e, _ in own]
        got = [(v, w) for v, w in got if v is not None]
        if got:
            centre[who] = unit(sum((unit(v) * w for v, w in got), np.zeros(len(got[0][0]))))
    pieces = [Piece(s, e, [], voice(s, e), (e - s) / 1000) for s, e in rest]
    named = len(people)
    if pieces:
        labels = cluster_pieces(pieces, o.cluster_threshold, None)
        for k in sorted(set(labels)):
            own = [p for p, x in zip(pieces, labels, strict=True) if x == k]
            vectors = [(p.embedding, p.seconds) for p in own if p.embedding]
            number = named + k
            if vectors and centre:
                mean = unit(sum((unit(v) * w for v, w in vectors), np.zeros(len(vectors[0][0]))))
                near = max(centre, key=lambda c: float(centre[c] @ mean))
                if float(centre[near] @ mean) >= o.cluster_threshold:
                    number = near
            turns += [(p.start_ms, p.end_ms, number) for p in own]
    joined: list[list[int]] = []
    for s, e, w in sorted(turns):
        if joined and joined[-1][2] == w and s - joined[-1][1] < 1500:
            joined[-1][1] = max(joined[-1][1], e)
        else:
            joined.append([s, e, w])
    order: dict[int, int] = {}
    out = [(s, e, order.setdefault(w, len(order))) for s, e, w in joined]
    return out, {order[i]: people[i] for i in order if i < named}

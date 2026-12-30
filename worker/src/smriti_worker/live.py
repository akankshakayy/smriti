"""Live transcription in the Indic worker (plan 10.23): the parts of a recording that
do not depend on the model, so they can be tested on their own.

While a meeting is recorded, the worker transcribes each track window by window as its
chunks arrive: speech and speaker changes from the diarizer, single-speaker pieces cut
at those turns, each brought to a common loudness, transcribed, and given a voice
embedding (kept in the worker's memory only, never sent or stored). A window ends at a
pause, never inside speech. Nothing is shown while the meeting runs.

When the recording ends, the rest is transcribed and the pieces' embeddings are
clustered into speakers here: by similarity first, and into the number of speakers
the meeting expects only when fewer voices were found (a target, not a cap, as for
diarization, 10.20). The result has the same shape as a whole-track job's, so the app
ingests it the same way (turns, one embedding per speaker for voice matching).
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from smriti_worker.diarization import SpeakerTurn

# Pieces shorter than this give unreliable embeddings: they take the speaker of the
# nearest clustered piece in time instead.
MIN_EMBED_SECONDS = 1.0
# Clusters with less speech than this (or this share of the track, if smaller) are
# scraps of someone already found, not people: they join the voice they are closest to
# (10.70), but never below the number of speakers the meeting expects.
FRAGMENT_SECONDS = 10.0
FRAGMENT_SHARE = 0.02


def safe_end(turns: Sequence[SpeakerTurn], available_ms: int, margin_ms: int) -> int | None:
    """Where a window can end: the end of the last turn that is followed by a pause and
    ends at least `margin_ms` before the audio received so far ends (speech that may
    still continue is left for the next window). None: no such pause yet."""
    limit = available_ms - margin_ms
    ordered = sorted(turns, key=lambda t: t.start_ms)
    best = None
    for i, turn in enumerate(ordered):
        if turn.end_ms > limit:
            break
        later = [t.start_ms for t in ordered[i + 1 :]]
        if all(start >= turn.end_ms for start in later):
            best = turn.end_ms
    return best


@dataclass
class Piece:
    start_ms: int
    end_ms: int
    segments: list[dict[str, Any]]
    embedding: list[float] | None
    seconds: float
    # From the separation model (LIVE_CLUSTER_MODEL, 10.70), which tells people apart;
    # `embedding` is the voiceprint model's, which names them. None: use `embedding`.
    separation: list[float] | None = None

    @property
    def voice(self) -> list[float] | None:
        return self.separation or self.embedding


@dataclass
class LiveTrack:
    """One track's progress: audio up to `processed_ms` is done."""

    source: str
    processed_ms: int = 0
    pieces: list[Piece] = field(default_factory=list)
    recognition_ms: int = 0
    # Where the separation library stopped, and what was done instead (10.78).
    handled: list[dict[str, Any]] = field(default_factory=list)


def _mean(vectors: list[list[float]], weights: list[float]) -> list[float]:
    matrix = np.asarray(vectors, dtype=np.float64)
    w = np.asarray(weights, dtype=np.float64)
    return [float(x) for x in (matrix * w[:, None]).sum(0) / (w.sum() or 1.0)]


def _agglomerate(
    vectors: list[list[float]], weights: list[float], threshold: float, target: int | None
) -> list[int]:
    """Merge the two most similar clusters (cosine of weighted centroids) while they are
    at least `threshold` similar, or, with `target`, until that many remain."""
    sums = np.asarray(vectors, dtype=np.float64) * np.asarray(weights)[:, None]
    members: list[list[int]] = [[i] for i in range(len(vectors))]
    alive = np.ones(len(vectors), dtype=bool)

    def unit(v: np.ndarray) -> np.ndarray:
        n = np.linalg.norm(v, axis=-1, keepdims=True)
        return v / np.where(n == 0, 1, n)

    sim = unit(sums) @ unit(sums).T
    np.fill_diagonal(sim, -np.inf)
    while alive.sum() > 1:
        masked = np.where(alive[:, None] & alive[None, :], sim, -np.inf)
        i, j = np.unravel_index(int(np.argmax(masked)), masked.shape)
        if target is not None:
            if alive.sum() <= target:
                break
        elif masked[i, j] < threshold:
            break
        sums[i] += sums[j]
        members[i] += members[j]
        alive[j] = False
        row = unit(sums[i]) @ unit(sums).T
        sim[i, :], sim[:, i] = row, row
        sim[i, i] = -np.inf
    labels = [0] * len(vectors)
    for n, k in enumerate(np.flatnonzero(alive)):
        for m in members[int(k)]:
            labels[m] = n
    return labels


def fold_fragments(
    vectors: list[list[float]], weights: list[float], labels: list[int], target: int | None
) -> list[int]:
    """Clusters too short to be a person join the closest longer one, shortest first,
    while more than `target` speakers remain. A track of only short clusters is left."""
    w = np.asarray(weights)
    v = np.asarray(vectors, dtype=np.float64) * w[:, None]
    out = np.asarray(labels)
    limit = min(FRAGMENT_SECONDS, FRAGMENT_SHARE * float(w.sum()))
    seconds = {int(k): float(w[out == k].sum()) for k in set(labels)}
    big = [k for k, s in seconds.items() if s >= limit]
    if not big:
        return labels

    def unit(x: np.ndarray) -> np.ndarray:
        return x / (np.linalg.norm(x) or 1.0)

    centres = {k: unit(v[out == k].sum(0)) for k in big}
    left = len(seconds)
    for k in sorted((k for k in seconds if k not in centres), key=lambda k: seconds[k]):
        if target and left <= target:
            break
        mine = unit(v[out == k].sum(0))
        out[out == k] = max(centres, key=lambda b: float(centres[b] @ mine))
        left -= 1
    return [int(x) for x in out]


def cluster_pieces(pieces: Sequence[Piece], threshold: float, target: int | None) -> list[int]:
    """A speaker number per piece, numbered by first appearance (0, 1, ...)."""
    usable = [i for i, p in enumerate(pieces) if p.voice and p.seconds >= MIN_EMBED_SECONDS]
    labels: dict[int, int] = {}
    if usable:
        vectors = [pieces[i].voice or [] for i in usable]
        weights = [pieces[i].seconds for i in usable]
        found = _agglomerate(vectors, weights, threshold, None)
        if target and len(set(found)) < target <= len(usable):
            found = _agglomerate(vectors, weights, threshold, target)
        else:
            found = fold_fragments(vectors, weights, found, target)
        labels = dict(zip(usable, found, strict=True))
    out: list[int] = []
    for i, piece in enumerate(pieces):
        if i in labels:
            out.append(labels[i])
            continue
        # The nearest clustered piece in time, else speaker 0.
        near = min(
            labels,
            key=lambda j: abs(pieces[j].start_ms - piece.start_ms),
            default=None,
        )
        out.append(labels[near] if near is not None else 0)
    order: dict[int, int] = {}
    return [order.setdefault(label, len(order)) for label in out]


def assemble(
    track: LiveTrack,
    *,
    duration_ms: int,
    threshold: float,
    target: int | None,
    diarize: bool,
    language: str,
    track_id: str,
) -> dict[str, Any]:
    """The track's result in the whole-track job's shape. `diarize` False (an online
    meeting's mic, the person recording): one speaker, no embeddings."""
    pieces = sorted(track.pieces, key=lambda p: p.start_ms)
    labels = cluster_pieces(pieces, threshold, target) if diarize else [0] * len(pieces)
    segments, turns = [], []
    for piece, speaker in zip(pieces, labels, strict=True):
        segments += [{**seg, "speaker": speaker} for seg in piece.segments]
        if (
            turns
            and turns[-1]["speaker"] == speaker
            and piece.start_ms - turns[-1]["end_ms"] < 1500
        ):
            turns[-1]["end_ms"] = piece.end_ms
        else:
            turns.append({"start_ms": piece.start_ms, "end_ms": piece.end_ms, "speaker": speaker})
    speakers = []
    if diarize:
        for speaker in sorted(set(labels)):
            own = [p for p, s in zip(pieces, labels, strict=True) if s == speaker]
            voiced = [p for p in own if p.embedding]
            if voiced:
                vectors = [p.embedding or [] for p in voiced]
                speakers.append(
                    {
                        "speaker": speaker,
                        "seconds": round(sum(p.seconds for p in own), 1),
                        "embedding": _mean(vectors, [p.seconds for p in voiced]),
                    }
                )
    return {
        "track_id": track_id,
        "source": track.source,
        "language": language,
        "duration_ms": duration_ms,
        "recognition_ms": track.recognition_ms,
        "segments": segments,
        "turns": turns,
        "speakers": speakers,
        "handled_windows": track.handled,
    }

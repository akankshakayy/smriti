"""Transcription and diarization metrics, standard library only.

- WER / CER: word / character edit distance over the reference length, on whole
  tracks (so a different segmentation is not an error), after normalization.
- Missed speech: seconds where the reference has speech and the ASR output has
  no segment at all (dropped or skipped audio, e.g. a window cut short).
- DER (diarization error rate): (missed + false alarm + speaker confusion) /
  reference speaker time, in 10 ms frames, no collar, overlap allowed, with the
  best one-to-one mapping between reference and hypothesis speakers.
- RTF (real-time factor): processing seconds / audio seconds (< 1 is faster
  than real time).
- cpWER (concatenated minimum-permutation WER, as in CHiME-6): each reference
  speaker's words against one hypothesis speaker's words, with the speaker
  mapping that gives the fewest errors; extra speakers count as all deletions or
  insertions. Equal to WER when every word went to the right speaker.
- Per-word attribution (`errors_per_reference_word`): a whole-track alignment
  whose errors are charged to reference words (insertions to the word before
  them), so a WER can be read for a subset of lines (overlap, short turns)
  without word timings in the hypothesis.
- [unclear] (eval/golden/CONVENTIONS.md): an `UNCLEAR` word in the reference
  matches any run of hypothesis words (also none) at no cost (`align`). It is not
  a reference word, and the hypothesis words it took are left out; both are
  counted (`unclear_spans`, `unclear_excluded_words`) instead.
"""

from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from itertools import permutations

from rapidfuzz.distance import Levenshtein

from smriti_eval.normalize import UNCLEAR, scored, words

FRAME_MS = 10
# Above this many speakers the mapping is found greedily instead of exactly.
EXACT_MAPPING_MAX_SPEAKERS = 7


@dataclass(frozen=True)
class Alignment:
    errors: int
    charged: list[int]  # errors charged to each reference word (0 on UNCLEAR)
    kept: list[int]  # indices of hypothesis words that were scored
    unclear_spans: int
    excluded: int  # hypothesis words taken by [unclear]


def _plain_alignment(ref: Sequence[Hashable], hyp: Sequence[Hashable]) -> Alignment:
    charged = [0] * len(ref)
    errors = 0
    for op in Levenshtein.editops(ref, hyp):
        errors += 1
        if not ref:
            continue
        if op.tag == "insert":
            charged[max(0, op.src_pos - 1)] += 1
        else:  # replace, delete
            charged[op.src_pos] += 1
    return Alignment(errors, charged, list(range(len(hyp))), 0, 0)


def align(ref: Sequence[Hashable], hyp: Sequence[Hashable]) -> Alignment:
    """One minimum alignment. Errors are charged to reference words: a word's own
    substitution or deletion, plus insertions that follow it (before the first
    word: the first word). An UNCLEAR reference word absorbs hypothesis words for
    free; among equally good alignments the one absorbing fewest is used."""
    if UNCLEAR not in ref:
        return _plain_alignment(ref, hyp)
    n, m = len(ref), len(hyp)
    inf = (n + m + 1, 0)
    # cost[i][j] = (errors, absorbed) for ref[:i] against hyp[:j]; move[i][j] how.
    cost = [[inf] * (m + 1) for _ in range(n + 1)]
    move = [[""] * (m + 1) for _ in range(n + 1)]
    cost[0][0] = (0, 0)
    for j in range(1, m + 1):
        cost[0][j], move[0][j] = (j, 0), "ins"
    for i in range(1, n + 1):
        unclear = ref[i - 1] == UNCLEAR
        for j in range(m + 1):
            options: list[tuple[tuple[int, int], str]] = []
            up = cost[i - 1][j]
            options.append(((up[0], up[1]), "skip") if unclear else ((up[0] + 1, up[1]), "del"))
            if j:
                left = cost[i][j - 1]
                if unclear:
                    options.append(((left[0], left[1] + 1), "absorb"))
                else:
                    options.append(((left[0] + 1, left[1]), "ins"))
                    diag = cost[i - 1][j - 1]
                    same = ref[i - 1] == hyp[j - 1]
                    options.append(((diag[0] + (not same), diag[1]), "match" if same else "sub"))
            cost[i][j], move[i][j] = min(options)
    charged = [0] * n
    kept: list[int] = []
    i, j = n, m
    while i or j:
        step = move[i][j]
        if step in ("match", "sub"):
            charged[i - 1] += step == "sub"
            kept.append(j - 1)
            i, j = i - 1, j - 1
        elif step in ("del", "skip"):
            charged[i - 1] += step == "del"
            i -= 1
        else:  # ins or absorb
            if step == "ins":
                charged[max(0, i - 1)] += 1
                kept.append(j - 1)
            j -= 1
    # An insertion right before the first word may land on a leading UNCLEAR:
    # move it to the nearest real word so charges still sum to the errors.
    real = [k for k, word in enumerate(ref) if word != UNCLEAR]
    for k, word in enumerate(ref):
        if word == UNCLEAR and charged[k] and real:
            target = min(real, key=lambda r: abs(r - k))
            charged[target] += charged[k]
            charged[k] = 0
    spans = sum(1 for word in ref if word == UNCLEAR)
    errors, absorbed = cost[n][m]
    return Alignment(errors, charged, sorted(kept), spans, absorbed)


def edit_distance(ref: Sequence[Hashable], hyp: Sequence[Hashable]) -> int:
    """Levenshtein distance (substitutions + deletions + insertions); an UNCLEAR
    reference word matches any run of hypothesis words."""
    if UNCLEAR not in ref:
        return Levenshtein.distance(ref, hyp)
    return align(ref, hyp).errors


def errors_per_reference_word(ref: Sequence[Hashable], hyp: Sequence[Hashable]) -> list[int]:
    """`align(ref, hyp).charged`: sums to `edit_distance` when `ref` has a real word."""
    return align(ref, hyp).charged


@dataclass(frozen=True)
class ErrorRate:
    errors: int
    reference_length: int

    @property
    def rate(self) -> float | None:
        return self.errors / self.reference_length if self.reference_length else None


def wer(reference: str, hypothesis: str, level: str = "romanized") -> ErrorRate:
    ref, hyp = words(reference, level), words(hypothesis, level)
    return ErrorRate(edit_distance(ref, hyp), len(scored(ref)))


def cer(reference: str, hypothesis: str, level: str = "romanized") -> ErrorRate:
    """Characters of the words WER scored: no [unclear] span, and none of the
    hypothesis words it took."""
    ref_words, hyp_words = words(reference, level), words(hypothesis, level)
    kept = align(ref_words, hyp_words).kept if UNCLEAR in ref_words else range(len(hyp_words))
    ref = " ".join(scored(ref_words))
    hyp = " ".join(hyp_words[k] for k in kept)
    return ErrorRate(Levenshtein.distance(ref, hyp), len(ref))


Interval = tuple[int, int]  # start_ms, end_ms


def union(intervals: Sequence[Interval]) -> list[Interval]:
    merged: list[Interval] = []
    for start, end in sorted(i for i in intervals if i[1] > i[0]):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def total_ms(intervals: Sequence[Interval]) -> int:
    return sum(end - start for start, end in union(intervals))


def missed_ms(reference: Sequence[Interval], hypothesis: Sequence[Interval]) -> int:
    """Reference speech time not covered by any hypothesis interval."""
    covered = 0
    hyp = union(hypothesis)
    for r_start, r_end in union(reference):
        for h_start, h_end in hyp:
            covered += max(0, min(r_end, h_end) - max(r_start, h_start))
    return total_ms(reference) - covered


Turn = tuple[int, int, str]  # start_ms, end_ms, speaker


@dataclass(frozen=True)
class DiarizationError:
    reference_ms: int
    missed_ms: int
    false_alarm_ms: int
    confusion_ms: int

    @property
    def rate(self) -> float | None:
        if not self.reference_ms:
            return None
        return (self.missed_ms + self.false_alarm_ms + self.confusion_ms) / self.reference_ms


def _frames(turns: Sequence[Turn], n: int) -> list[frozenset[str]]:
    sets: list[set[str]] = [set() for _ in range(n)]
    for start, end, speaker in turns:
        for f in range(start // FRAME_MS, min(n, -(-end // FRAME_MS))):
            sets[f].add(speaker)
    return [frozenset(s) for s in sets]


def _best_mapping(
    overlap: dict[tuple[str, str], int], refs: list[str], hyps: list[str]
) -> dict[str, str]:
    """Hypothesis speaker -> reference speaker maximizing the matched time."""
    if max(len(refs), len(hyps)) <= EXACT_MAPPING_MAX_SPEAKERS:
        best: dict[str, str] = {}
        best_score = -1
        small, large = (hyps, refs) if len(hyps) <= len(refs) else (refs, hyps)
        for chosen in permutations(large, len(small)):
            pairs = list(zip(small, chosen, strict=True))
            mapping = dict(pairs) if small is hyps else {h: r for r, h in pairs}
            score = sum(overlap.get((r, h), 0) for h, r in mapping.items())
            if score > best_score:
                best, best_score = mapping, score
        return best
    mapping: dict[str, str] = {}
    for (r, h), _ in sorted(overlap.items(), key=lambda kv: -kv[1]):
        if h not in mapping and r not in mapping.values():
            mapping[h] = r
    return mapping


def der(reference: Sequence[Turn], hypothesis: Sequence[Turn]) -> DiarizationError:
    end = max([t[1] for t in [*reference, *hypothesis]], default=0)
    n = -(-end // FRAME_MS)
    ref_frames, hyp_frames = _frames(reference, n), _frames(hypothesis, n)
    overlap: dict[tuple[str, str], int] = {}
    for r_set, h_set in zip(ref_frames, hyp_frames, strict=True):
        for r in r_set:
            for h in h_set:
                overlap[(r, h)] = overlap.get((r, h), 0) + 1
    mapping = _best_mapping(
        overlap, sorted({t[2] for t in reference}), sorted({t[2] for t in hypothesis})
    )
    ref_total = missed = false_alarm = confusion = 0
    for r_set, h_set in zip(ref_frames, hyp_frames, strict=True):
        n_ref, n_hyp = len(r_set), len(h_set)
        correct = len(r_set & {mapping[h] for h in h_set if h in mapping})
        ref_total += n_ref
        missed += max(0, n_ref - n_hyp)
        false_alarm += max(0, n_hyp - n_ref)
        confusion += min(n_ref, n_hyp) - correct
    return DiarizationError(
        ref_total * FRAME_MS, missed * FRAME_MS, false_alarm * FRAME_MS, confusion * FRAME_MS
    )


def _min_cost_assignment(cost: list[list[int]]) -> int:
    """Smallest total of one entry per row and column of a square matrix."""
    n = len(cost)
    if n <= EXACT_MAPPING_MAX_SPEAKERS + 1:
        return min(
            (sum(cost[i][j] for i, j in enumerate(p)) for p in permutations(range(n))),
            default=0,
        )
    total, rows, columns = 0, set(), set()
    for i, j in sorted(
        ((i, j) for i in range(n) for j in range(n)), key=lambda ij: cost[ij[0]][ij[1]]
    ):
        if i not in rows and j not in columns:
            rows.add(i)
            columns.add(j)
            total += cost[i][j]
    return total


def cp_wer(
    reference: dict[str, Sequence[Hashable]], hypothesis: dict[str, Sequence[Hashable]]
) -> ErrorRate:
    """cpWER over already-normalized words per speaker (labels need not match)."""
    refs = [list(v) for v in reference.values()]
    hyps = [list(v) for v in hypothesis.values()]
    n = max(len(refs), len(hyps))
    refs += [[] for _ in range(n - len(refs))]
    hyps += [[] for _ in range(n - len(hyps))]
    cost = [[edit_distance(r, h) for h in hyps] for r in refs]
    return ErrorRate(_min_cost_assignment(cost), sum(len(scored(r)) for r in refs))

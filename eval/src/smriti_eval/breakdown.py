"""Which reference lines are hard, and who said each hypothesis word.

- Overlap: a reference line overlaps another speaker's reference turn (on any
  track of the sample: in an online meeting the far end talking over the mic is
  overlap too) by at least OVERLAP_MIN_MS.
- Short turn: the line belongs to a reference turn shorter than SHORT_TURN_MS
  (backchannels, quick answers: where diarization and ASR both struggle).
- The speaker of a line is the reference turn on its track it overlaps most.
- The speaker of a hypothesis word is the diarizer turn it overlaps most (by word
  timings; a segment without word timings, e.g. from Sarvam, goes as a whole).
"""

from collections.abc import Sequence

from smriti_eval.golden import Line, Sample, Turn
from smriti_worker.asr import AsrSegment
from smriti_worker.diarization import SpeakerTurn

OVERLAP_MIN_MS = 200
SHORT_TURN_MS = 2000
UNKNOWN_SPEAKER = "?"


def _overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    return max(0, min(a_end, b_end) - max(a_start, b_start))


def turn_of(line: Line, turns: Sequence[Turn]) -> Turn | None:
    """The reference turn on the line's track that it overlaps most."""
    best, best_ms = None, 0
    for turn in turns:
        if turn.source != line.source:
            continue
        ms = _overlap(line.start_ms, line.end_ms, turn.start_ms, turn.end_ms)
        if ms > best_ms:
            best, best_ms = turn, ms
    return best


def speaker_key(source: str, speaker: str) -> str:
    """Speakers are per track: the same label on two tracks is two people."""
    return f"{source}:{speaker}"


def line_categories(sample: Sample, line: Line) -> list[str]:
    turn = turn_of(line, sample.turns)
    me = speaker_key(line.source, turn.speaker) if turn else None
    overlapped = any(
        speaker_key(t.source, t.speaker) != me
        and _overlap(line.start_ms, line.end_ms, t.start_ms, t.end_ms) >= OVERLAP_MIN_MS
        for t in sample.turns
    )
    length = (turn.end_ms - turn.start_ms) if turn else (line.end_ms - line.start_ms)
    return [
        "overlap" if overlapped else "no_overlap",
        "short_turn" if length < SHORT_TURN_MS else "long_turn",
    ]


def reference_speaker(line: Line, turns: Sequence[Turn]) -> str:
    turn = turn_of(line, turns)
    return speaker_key(line.source, turn.speaker if turn else UNKNOWN_SPEAKER)


def _diarized_speaker(start: int, end: int, turns: Sequence[SpeakerTurn]) -> str:
    best, best_ms = None, 0
    for turn in turns:
        ms = _overlap(start, end, turn.start_ms, turn.end_ms)
        if ms > best_ms:
            best, best_ms = turn, ms
    if best is None and turns:  # in a gap: the nearest turn
        best = min(turns, key=lambda t: min(abs(t.start_ms - end), abs(start - t.end_ms)))
    return str(best.speaker) if best else UNKNOWN_SPEAKER


def hypothesis_by_speaker(
    source: str, segments: Sequence[AsrSegment], turns: Sequence[SpeakerTurn]
) -> dict[str, str]:
    """The hypothesis text per diarized speaker, in time order."""
    pieces: dict[str, list[str]] = {}
    for seg in sorted(segments, key=lambda s: s.start_ms):
        if seg.words:
            for w in seg.words:
                key = speaker_key(source, _diarized_speaker(w.start_ms, w.end_ms, turns))
                pieces.setdefault(key, []).append(w.word.strip())
        else:
            key = speaker_key(source, _diarized_speaker(seg.start_ms, seg.end_ms, turns))
            pieces.setdefault(key, []).append(seg.text)
    return {k: " ".join(v) for k, v in pieces.items()}

"""The compact transcript (plan 10.34): the one format summaries and action points
give the LLM, with fewer tokens than one full line per segment.

Each speaker turn gets one header (speaker label and audio track), and the lines under
it carry only their reference and text; no timestamps (no prompt uses them). The
references stay one per line, so citations still name exact lines:

    Speaker 1 (mic):
    [S1] Chalo shuru karte hain.
    [S2] Aaj ka agenda vendor onboarding hai.
    Speaker 2 (system):
    [S3] KYC checks kal khatam ho gaye.

Everything is XML-escaped, so nothing said can close the data block (plan 6.3).
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from xml.sax.saxutils import escape

# Roughly what one header costs, spread over a turn when sizing parts.
HEADER_CHARS = 28


@dataclass(frozen=True)
class CompactLine:
    ref: str
    speaker: str | None
    source: str | None
    text: str


def speaker_of(line: CompactLine) -> str:
    who = line.speaker or "unknown speaker"
    return f"{who} ({line.source})" if line.source else who


def compact_transcript(lines: Iterable[CompactLine]) -> str:
    out: list[str] = []
    current: str | None = None
    for line in lines:
        who = speaker_of(line)
        if who != current:
            out.append(f"{escape(who)}:")
            current = who
        out.append(f"[{escape(line.ref)}] {escape(line.text)}")
    return "\n".join(out)


def compact_size(line: CompactLine) -> int:
    """Characters a line adds to the compact transcript (its share of a header included),
    for cutting long meetings into parts."""
    return len(line.ref) + len(line.text) + 4 + HEADER_CHARS // 4


def chunk(lines: Sequence[CompactLine], max_chars: int) -> list[list[int]]:
    """Positions of consecutive lines in parts of at most max_chars compact characters
    (a single longer line gets a part of its own)."""
    parts: list[list[int]] = []
    size = 0
    for i, line in enumerate(lines):
        length = compact_size(line)
        if parts and size + length <= max_chars:
            parts[-1].append(i)
            size += length
        else:
            parts.append([i])
            size = length + HEADER_CHARS
    return parts

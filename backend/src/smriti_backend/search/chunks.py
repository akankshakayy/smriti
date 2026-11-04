"""Retrieval chunks: a meeting's transcript cut into speaker turns.

A chunk is consecutive segments of one speaker on one track. A turn longer than
max_ms is cut at a segment boundary once the chunk is at least min_ms long (so
turns become pieces of about 30-60 seconds). Without speaker labels (a raw
transcript), each track is cut the same way by time alone. Every chunk keeps the
ids of its segments, which is what a search result cites.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from smriti_backend import textnorm


@dataclass(frozen=True)
class SegmentRow:
    id: str
    source: str | None
    speaker_label: str | None
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class Chunk:
    position: int
    source: str | None
    start_ms: int
    end_ms: int
    speakers: list[str]
    speaker_labels: list[str]
    segment_ids: list[str]
    text: str

    @property
    def search_text(self) -> str:
        return search_text(self.text)


def search_text(text: str) -> str:
    """What keyword search matches: the normalized words and their cross-script keys."""
    return f"{textnorm.basic(text)} {textnorm.romanized(text)}".strip()


def build_chunks(
    segments: Sequence[SegmentRow],
    names: Mapping[str, str],
    *,
    max_ms: int,
    min_ms: int,
) -> list[Chunk]:
    """Chunks of these segments; `names` maps speaker labels to display names."""
    ordered = sorted(segments, key=lambda s: (s.start_ms, s.source or "", s.end_ms))
    groups: list[list[SegmentRow]] = []
    for seg in ordered:
        if not seg.text.strip():
            continue
        if groups:
            current = groups[-1]
            same_turn = (seg.source, seg.speaker_label) == (
                current[0].source,
                current[0].speaker_label,
            )
            length = current[-1].end_ms - current[0].start_ms
            too_long = seg.end_ms - current[0].start_ms > max_ms and length >= min_ms
            if same_turn and not too_long:
                current.append(seg)
                continue
        groups.append([seg])

    chunks = []
    for position, group in enumerate(groups):
        labels = [s.speaker_label for s in group if s.speaker_label]
        unique_labels = list(dict.fromkeys(labels))
        chunks.append(
            Chunk(
                position=position,
                source=group[0].source,
                start_ms=group[0].start_ms,
                end_ms=max(s.end_ms for s in group),
                speakers=[names.get(label, label) for label in unique_labels],
                speaker_labels=unique_labels,
                segment_ids=[s.id for s in group],
                text=" ".join(" ".join(s.text.split()) for s in group),
            )
        )
    return chunks

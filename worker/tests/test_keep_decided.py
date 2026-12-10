"""10.53: Re-identify keeps the speakers people decided (pure part, synthetic pieces)."""

import uuid
from dataclasses import dataclass

from smriti_backend.conversations.models import TrackSource
from smriti_worker.keep_decided import PIN_BASE, Decided, DecidedLine, pin_decided_pieces

SYS = TrackSource.SYSTEM


@dataclass(frozen=True)
class P:
    source_segment_id: uuid.UUID
    source: TrackSource
    start_ms: int
    end_ms: int
    text: str
    language: str | None
    speaker: int | None


def piece(start: int, end: int, speaker: int) -> P:
    return P(uuid.uuid4(), SYS, start, end, "", None, speaker)


def test_decided_speech_keeps_its_label_and_the_rest_is_renumbered_after_old_labels() -> None:
    # New clustering: one cluster (0) now spans the decided speaker's speech and more.
    pieces = [piece(0, 10_000, 0), piece(10_000, 20_000, 0), piece(20_000, 30_000, 1)]
    labels = {(SYS, 0): "Speaker 1", (SYS, 1): "Speaker 2"}
    decided = Decided(
        lines=[DecidedLine("system", 0, 10_000, "Speaker 4")],
        labels={"Speaker 4"},
        all_labels={"Speaker 1", "Speaker 2", "Speaker 3", "Speaker 4"},
    )
    out, new_labels, stats = pin_decided_pieces(pieces, labels, decided)
    by = [new_labels[(p.source, p.speaker)] for p in out]
    assert by[0] == "Speaker 4"  # the decided speech keeps its speaker and name
    assert by[1] not in decided.all_labels and by[2] not in decided.all_labels
    assert by[1] != by[2]
    assert stats["kept_speakers"] == 1 and stats["kept_seconds"] == 10.0
    assert out[0].speaker is not None and out[0].speaker <= PIN_BASE


def test_a_piece_only_partly_inside_decided_speech_is_left_to_the_clustering() -> None:
    pieces = [piece(0, 10_000, 0)]
    labels = {(SYS, 0): "Speaker 1"}
    decided = Decided(lines=[DecidedLine("system", 0, 4_000, "Speaker 2")], labels={"Speaker 2"},
                      all_labels={"Speaker 2"})  # fmt: skip
    out, new_labels, stats = pin_decided_pieces(pieces, labels, decided)
    assert new_labels[(SYS, out[0].speaker)] == "Speaker 1"
    assert stats["kept_speakers"] == 0


def test_decided_lines_on_another_track_do_not_pin() -> None:
    pieces = [piece(0, 10_000, 0)]
    labels = {(SYS, 0): "Speaker 1"}
    decided = Decided(lines=[DecidedLine("mic", 0, 10_000, "Speaker 9")], labels={"Speaker 9"},
                      all_labels={"Speaker 9"})  # fmt: skip
    out, new_labels, _ = pin_decided_pieces(pieces, labels, decided)
    assert new_labels[(SYS, out[0].speaker)] == "Speaker 1"

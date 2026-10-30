"""How raw segments are split and labelled from speaker turns (no database)."""

import uuid

from smriti_backend.conversations.models import TrackSource
from smriti_worker.diarization import SpeakerTurn
from smriti_worker.diarize import (
    Piece,
    RawSegment,
    Word,
    speaker_at,
    speaker_labels,
    split_by_speaker,
)


def words(*spans: tuple[int, int, str]) -> list[Word]:
    return [Word(start, end, text) for start, end, text in spans]


def raw(
    text: str, start: int, end: int, ws: list[Word], source: TrackSource = TrackSource.MIC
) -> RawSegment:
    return RawSegment(uuid.uuid4(), source, start, end, text, "hi", ws)


TWO_SPEAKERS = [SpeakerTurn(0, 2000, 0), SpeakerTurn(2000, 5000, 1)]


def test_speaker_with_most_overlap_wins() -> None:
    assert speaker_at(1500, 2600, TWO_SPEAKERS) == 1
    assert speaker_at(1000, 1900, TWO_SPEAKERS) == 0


def test_word_in_a_short_gap_takes_the_nearest_turn() -> None:
    turns = [SpeakerTurn(0, 1000, 0), SpeakerTurn(3000, 4000, 1)]
    assert speaker_at(1200, 1400, turns) == 0
    assert speaker_at(2700, 2900, turns) == 1


def test_word_far_from_any_turn_is_unknown() -> None:
    assert speaker_at(9000, 9500, TWO_SPEAKERS) is None
    assert speaker_at(0, 100, []) is None


def test_segment_with_one_speaker_keeps_raw_text_and_timing() -> None:
    segment = raw(
        "Chalo shuru karte hain",
        0,
        1900,
        words(
            (0, 400, " Chalo"), (450, 900, " shuru"), (950, 1400, " karte"), (1450, 1900, " hain")
        ),
    )

    [piece] = split_by_speaker(segment, TWO_SPEAKERS)

    assert piece == Piece(segment.id, TrackSource.MIC, 0, 1900, "Chalo shuru karte hain", "hi", 0)


def test_segment_is_split_where_the_speaker_changes() -> None:
    segment = raw(
        "Deadline Friday hai? Haan, Friday tak.",
        800,
        4200,
        words(
            (800, 1200, " Deadline"),
            (1250, 1600, " Friday"),
            (1650, 1950, " hai?"),
            (2300, 2700, " Haan,"),
            (2800, 3300, " Friday"),
            (3400, 4200, " tak."),
        ),
    )

    pieces = split_by_speaker(segment, TWO_SPEAKERS)

    assert [(p.start_ms, p.end_ms, p.text, p.speaker) for p in pieces] == [
        (800, 1950, "Deadline Friday hai?", 0),
        (2300, 4200, "Haan, Friday tak.", 1),
    ]
    assert {p.source_segment_id for p in pieces} == {segment.id}


def test_short_blip_is_not_split_off() -> None:
    # One 300 ms word overlapping another voice (e.g. crosstalk) stays with its sentence.
    turns = [SpeakerTurn(0, 5000, 0), SpeakerTurn(1000, 1300, 1)]
    turns_for_word = [
        SpeakerTurn(0, 1000, 0),
        SpeakerTurn(1000, 1300, 1),
        SpeakerTurn(1300, 5000, 0),
    ]
    segment = raw(
        "We ship it on Monday",
        0,
        3000,
        words(
            (0, 500, " We"),
            (550, 900, " ship"),
            (1000, 1300, " it"),
            (1400, 2000, " on"),
            (2100, 3000, " Monday"),
        ),
    )

    for t in (turns, turns_for_word):
        [piece] = split_by_speaker(segment, t)
        assert piece.text == "We ship it on Monday"
        assert piece.speaker == 0


def test_unknown_words_join_their_neighbours() -> None:
    turns = [SpeakerTurn(0, 1000, 0)]
    segment = raw(
        "ok so then", 0, 6000, words((0, 800, " ok"), (900, 1000, " so"), (5000, 6000, " then"))
    )

    [piece] = split_by_speaker(segment, turns)

    assert piece.speaker == 0


def test_segment_without_words_uses_its_whole_span() -> None:
    segment = raw("Hello everyone", 2100, 4000, [])

    [piece] = split_by_speaker(segment, TWO_SPEAKERS)

    assert (piece.text, piece.speaker) == ("Hello everyone", 1)


def test_no_turns_means_no_speaker() -> None:
    segment = raw("Hello", 0, 1000, words((0, 1000, " Hello")))

    [piece] = split_by_speaker(segment, [])

    assert piece.speaker is None


def test_labels_follow_first_appearance_and_keep_tracks_apart() -> None:
    def piece(source: TrackSource, start: int, speaker: int | None) -> Piece:
        return Piece(uuid.uuid4(), source, start, start + 500, "x", None, speaker)

    pieces = [
        piece(TrackSource.MIC, 3000, 1),
        piece(TrackSource.SYSTEM, 1000, 0),
        piece(TrackSource.MIC, 2000, 0),
        piece(TrackSource.MIC, 4000, None),
        piece(TrackSource.MIC, 5000, 0),
    ]

    assert speaker_labels(pieces) == {
        (TrackSource.SYSTEM, 0): "Speaker 1",
        (TrackSource.MIC, 0): "Speaker 2",
        (TrackSource.MIC, 1): "Speaker 3",
    }

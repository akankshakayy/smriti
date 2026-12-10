"""10.49: speaker separation scored against corrected lines (synthetic meetings)."""

from smriti_worker.diar_score import RefLine, Turn, ref_turns, score, speech_vs_lines


def line(start_s: float, end_s: float, person: str, hyp: str | None, moved: bool = False,
         source: str = "mic") -> RefLine:  # fmt: skip
    return RefLine(source, int(start_s * 1000), int(end_s * 1000), person, hyp, moved)


def test_perfect_separation_has_no_error() -> None:
    lines = [line(0, 20, "u:a", "S1"), line(20, 40, "n:b", "S2"), line(40, 60, "u:a", "S1")]
    out = score(lines)
    assert out["error_rate"] == 0 and out["confusion"] == 0
    assert out["count_error"] == 0 and out["people_split"] == 0
    assert out["speakers_holding_two_or_more"] == 0


def test_two_people_in_one_speaker_is_confusion_and_a_merged_speaker() -> None:
    # Diarization put B's 30 s into A's speaker; the owner moved them (corrected).
    lines = [line(0, 60, "u:a", "S1"), line(60, 90, "n:b", "S1", moved=True)]
    out = score(lines)
    assert out["confusion"] == round(30 / 90, 4)
    assert out["count_error"] == -1
    assert out["speakers_holding_two_or_more"] == 1
    assert out["corrected_lines"] == 1 and out["corrected_seconds"] == 30.0


def test_one_person_split_across_two_speakers() -> None:
    lines = [line(0, 40, "u:a", "S1"), line(40, 80, "u:a", "S2", moved=True),
             line(80, 100, "n:b", "S3")]  # fmt: skip
    out = score(lines)
    assert out["people_split"] == 1 and out["count_error"] == 1
    person_a = out["per_person"][0]
    assert person_a["speakers"] == 2 and person_a["main_speaker_share"] == 0.5


def test_short_turns_and_overlap_are_reported_apart() -> None:
    lines = [
        line(0, 30, "u:a", "S1"),
        line(30, 31.5, "n:b", "S1", moved=True),  # a short interjection, missed
        line(31.5, 60, "u:a", "S1"),
        line(50, 55, "n:c", "S2", source="mic"),  # overlapping speech
    ]
    out = score(lines)
    assert out["short_turns"]["confusion"] == 1.0
    assert out["long_turns"]["error_rate"] is not None
    assert out["overlap"]["seconds"] == 5.0


def test_turns_from_another_diarizer_are_scored_on_the_same_lines() -> None:
    lines = [line(0, 20, "u:a", "S1"), line(20, 40, "n:b", "S1", moved=True)]
    turns = [Turn("mic", 0, 20_000, "x"), Turn("mic", 20_000, 40_000, "y"),
             Turn("mic", 50_000, 60_000, "y")]  # fmt: skip
    out = score(lines, turns)
    assert out["error_rate"] == 0
    assert out["outside_lines_seconds"] == 10.0
    missing = score(lines, [Turn("mic", 0, 20_000, "x")])
    assert missing["missed"] == 0.5


def test_ref_turns_join_consecutive_lines_of_one_person() -> None:
    lines = [line(0, 5, "u:a", "S1"), line(5.5, 9, "u:a", "S1"), line(9, 10, "n:b", "S1")]
    assert [(s, e, p) for _, s, e, p in ref_turns(lines)] == [
        (0, 9000, "u:a"),
        (9000, 10000, "n:b"),
    ]


def test_speech_vs_lines_finds_missed_and_false_speech() -> None:
    out = speech_vs_lines([(0, 10_000), (20_000, 30_000)], [(0, 10_000), (40_000, 45_000)])
    assert out["missed_speech_seconds"] == 10.0 and out["missed_speech"] == 0.5
    assert out["false_speech_seconds"] == 5.0

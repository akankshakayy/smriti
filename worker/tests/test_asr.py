"""The faster-whisper adapter, without the model: Hindi text cut by the decoder
inside a multi-byte character, windows that hit the token limit, and the
settings that keep Hindi under it."""

import io
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from smriti_backend.settings import Settings
from smriti_worker.asr import (
    REPLACEMENT_CHAR,
    WINDOW_TOKEN_LIMIT,
    AsrWord,
    FasterWhisperTranscriber,
    repair_decoded,
    to_segment,
    to_segments,
)

# From the "Website SEO" recording: every Devanagari character is 3 bytes of UTF-8.
HINDI = "गूगल को कंटेंट में दिखाना है अब"


def cut_inside_last_character(text: str) -> str:
    """What Whisper's decoder returns when it stops after the first byte of the
    last character: bytes decoded with errors="replace"."""
    data = text.encode()
    return data[: len(data) - 2].decode("utf-8", errors="replace")


def test_a_split_devanagari_character_decodes_as_replacement_char() -> None:
    cut = cut_inside_last_character(HINDI)

    assert cut.endswith(REPLACEMENT_CHAR)
    assert cut[:-1] == HINDI[:-1]


def test_repair_removes_the_broken_character_and_counts_it() -> None:
    text, removed = repair_decoded(cut_inside_last_character(HINDI))

    assert removed == 1
    assert REPLACEMENT_CHAR not in text
    assert text == HINDI[:-1].strip()
    text.encode("utf-8")  # valid text throughout


def test_repair_leaves_clean_text_alone() -> None:
    assert repair_decoded(HINDI) == (HINDI, 0)
    assert repair_decoded("Hello, sab theek hai?") == ("Hello, sab theek hai?", 0)


@dataclass
class FakeSegment:
    """The fields of faster_whisper.transcribe.Segment that we read."""

    start: float
    end: float
    text: str
    tokens: list[int]
    seek: int = 0
    avg_logprob: float = -0.2
    no_speech_prob: float = 0.01
    words: list[Any] = field(default_factory=list)


def word(start: float, end: float, text: str) -> SimpleNamespace:
    return SimpleNamespace(start=start, end=end, word=text, probability=0.9)


def test_segment_cut_mid_character_is_stored_clean() -> None:
    cut = cut_inside_last_character(HINDI)
    seg = FakeSegment(
        131.42,
        145.84,
        " " + cut,
        tokens=list(range(221)),
        words=[word(131.4, 131.9, " गूगल"), word(145.0, 145.5, " अब"), word(145.5, 145.84, " �")],
    )

    result = to_segment(seg, language=None)  # type: ignore[arg-type]

    assert REPLACEMENT_CHAR not in result.text
    assert result.text == HINDI[:-1].strip()
    assert result.replacement_chars_removed == 1
    assert result.token_count == 221
    # The word that was only a broken character is gone; real words keep their spacing.
    assert result.words == [
        AsrWord(131400, 131900, " गूगल", 0.9),
        AsrWord(145000, 145500, " अब", 0.9),
    ]
    assert (result.start_ms, result.end_ms) == (131420, 145840)


def test_segments_of_a_window_at_the_token_limit_are_flagged() -> None:
    full_window = [
        FakeSegment(20.0, 31.0, " " + HINDI, tokens=list(range(150)), seek=2000),
        FakeSegment(
            31.0, 34.9, " " + HINDI, tokens=list(range(WINDOW_TOKEN_LIMIT - 150)), seek=2000
        ),
    ]
    roomy_window = [FakeSegment(35.0, 40.0, " " + HINDI, tokens=list(range(60)), seek=3500)]

    result = to_segments([*full_window, *roomy_window], language="hi")  # type: ignore[list-item]

    assert [s.window_token_limit_reached for s in result] == [True, True, False]
    assert [s.token_count for s in result] == [150, WINDOW_TOKEN_LIMIT - 150, 60]


class RecordingModel:
    """Stands in for WhisperModel; records the options it was called with."""

    def __init__(self) -> None:
        self.options: dict[str, Any] = {}

    def transcribe(self, audio: object, **options: Any) -> tuple[list[FakeSegment], Any]:  # noqa: ANN401
        self.options = options
        info = SimpleNamespace(language="hi", language_probability=0.99, duration=15.0)
        return [FakeSegment(0.9, 13.1, " " + HINDI, tokens=list(range(40)))], info


@pytest.mark.parametrize(("chunk", "condition"), [(15, False), (30, True)])
def test_window_length_and_prompt_come_from_settings(chunk: int, condition: bool) -> None:
    transcriber = FasterWhisperTranscriber(
        Settings(asr_chunk_length_seconds=chunk, asr_condition_on_previous_text=condition)
    )
    model = RecordingModel()
    transcriber._model = model  # type: ignore[assignment]

    result = transcriber.transcribe(io.BytesIO(b"audio"))

    assert model.options["chunk_length"] == chunk
    assert model.options["condition_on_previous_text"] is condition
    assert model.options["word_timestamps"] is True
    assert [s.text for s in result.segments] == [HINDI]
    assert result.segments[0].token_count == 40


def test_windows_are_short_by_default() -> None:
    assert Settings().asr_chunk_length_seconds == 10

"""The faster-whisper adapter, without the model: Hindi text cut by the decoder
inside a multi-byte character, windows that hit the token limit, and the
settings that keep Hindi under it."""

import io
import wave
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from smriti_backend.settings import Settings
from smriti_worker.asr import (
    REPLACEMENT_CHAR,
    SAMPLE_RATE,
    WINDOW_TOKEN_LIMIT,
    AsrWord,
    FasterWhisperTranscriber,
    decode_stream,
    repair_decoded,
    split_stream,
    to_segment,
    to_segments,
)

# Synthetic Hindi: every Devanagari character is 3 bytes of UTF-8.
HINDI = "हम सोमवार को नया प्लान दिखाएंगे अब"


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
        words=[word(131.4, 131.9, " हम"), word(145.0, 145.5, " अब"), word(145.5, 145.84, " �")],
    )

    result = to_segment(seg, language=None)  # type: ignore[arg-type]

    assert REPLACEMENT_CHAR not in result.text
    assert result.text == HINDI[:-1].strip()
    assert result.replacement_chars_removed == 1
    assert result.token_count == 221
    # The word that was only a broken character is gone; real words keep their spacing.
    assert result.words == [
        AsrWord(131400, 131900, " हम", 0.9),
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

    result = transcriber.transcribe(wav(np.zeros(15 * SAMPLE_RATE, dtype=np.int16)))

    assert model.options["chunk_length"] == chunk
    assert model.options["condition_on_previous_text"] is condition
    assert model.options["word_timestamps"] is True
    assert [s.text for s in result.segments] == [HINDI]
    assert result.segments[0].token_count == 40


def test_windows_are_short_by_default() -> None:
    assert Settings().asr_chunk_length_seconds == 10


# --- Long tracks in pieces (memory stays flat however long the meeting) ---


def wav(samples: np.ndarray, rate: int = SAMPLE_RATE) -> io.BytesIO:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(samples.astype(np.int16).tobytes())
    buffer.seek(0)
    return buffer


def speech_with_gap(seconds: int, gap_at: float, rate: int = 1000) -> np.ndarray:
    """Loud noise ("speech") with half a second of silence at `gap_at` seconds."""
    samples = np.random.default_rng(0).integers(-8000, 8000, seconds * rate).astype(np.int16)
    start = int(gap_at * rate)
    samples[start : start + rate // 2] = 0
    return samples


def chunked(samples: np.ndarray, size: int) -> list[np.ndarray]:
    return [samples[i : i + size] for i in range(0, len(samples), size)]


def test_pieces_are_cut_in_the_quiet_moment_before_the_target_length() -> None:
    samples = speech_with_gap(60, gap_at=22.0)  # 1 kHz for speed: 22 s = sample 22000

    pieces = list(
        split_stream(
            chunked(samples, 700), piece_samples=25_000, search_samples=5_000, frame_samples=100
        )
    )

    first_offset, first = pieces[0]
    assert first_offset == 0
    assert 22_000 <= len(first) <= 22_500  # inside the silence, not at 25 s mid-"word"
    # Nothing lost or repeated, offsets continuous.
    assert np.array_equal(np.concatenate([p for _, p in pieces]), samples)
    offsets = [o for o, _ in pieces]
    assert offsets == [sum(len(p) for _, p in pieces[:i]) for i in range(len(pieces))]
    assert all(len(p) <= 25_000 for _, p in pieces)


def test_piece_length_zero_keeps_the_whole_track() -> None:
    samples = speech_with_gap(10, gap_at=5.0)

    pieces = list(split_stream(chunked(samples, 333), 0, 1000, 100))

    assert len(pieces) == 1
    assert np.array_equal(pieces[0][1], samples)


def test_decoding_streams_the_whole_track_at_16_khz() -> None:
    samples = speech_with_gap(3, gap_at=1.0, rate=8000)

    decoded = np.concatenate(list(decode_stream(wav(samples, rate=8000))))

    assert decoded.dtype == np.int16
    assert abs(len(decoded) - 3 * SAMPLE_RATE) <= 64


class PieceModel:
    """Says one segment (with a word) one second into every piece it is given."""

    def __init__(self) -> None:
        self.lengths: list[float] = []

    def transcribe(self, audio: np.ndarray, **options: Any) -> tuple[list[FakeSegment], Any]:  # noqa: ANN401
        assert audio.dtype == np.float32
        self.lengths.append(len(audio) / SAMPLE_RATE)
        language = "en" if len(self.lengths) == 3 else "hi"
        info = SimpleNamespace(language=language, language_probability=0.9, duration=0.0)
        word = SimpleNamespace(start=1.0, end=1.5, word=" हम", probability=0.8)
        return [FakeSegment(1.0, 2.0, " " + HINDI, tokens=[1, 2], words=[word])], info


def test_a_long_track_is_transcribed_in_pieces_on_the_track_clock() -> None:
    samples = np.random.default_rng(1).integers(-8000, 8000, 50 * SAMPLE_RATE).astype(np.int16)
    for quiet in (19, 38):  # quiet moments just before each 20 s target
        samples[quiet * SAMPLE_RATE : quiet * SAMPLE_RATE + SAMPLE_RATE // 2] = 0
    transcriber = FasterWhisperTranscriber(Settings(asr_piece_seconds=20))
    model = PieceModel()
    transcriber._model = model  # type: ignore[assignment]

    result = transcriber.transcribe(wav(samples))

    assert len(model.lengths) == 3
    assert all(length <= 20 for length in model.lengths)
    starts = [s.start_ms for s in result.segments]
    assert starts[0] == 1000
    assert 19_000 + 1000 <= starts[1] <= 19_500 + 1000  # cut in the first quiet moment
    assert [s.words[0].start_ms - s.start_ms for s in result.segments] == [0, 0, 0]
    assert result.duration_ms == 50_000
    assert result.language == "hi"  # most of the audio

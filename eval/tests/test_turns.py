"""Per-turn transcription: how turns become cuts, and how cut results come back
on the track's clock with their speakers (fake recognizer, synthetic audio)."""

import io
from typing import BinaryIO

import numpy as np

from smriti_eval import turns
from smriti_worker.asr import SAMPLE_RATE, AsrResult, AsrSegment
from smriti_worker.diarization import SpeakerTurn


def noise(seconds: float) -> np.ndarray:
    n = int(seconds * SAMPLE_RATE)
    return np.random.default_rng(0).integers(-8000, 8000, n).astype(np.int16)


def test_same_speaker_turns_close_together_are_merged() -> None:
    merged = turns.merge_turns(
        [
            SpeakerTurn(0, 2_000, 0),
            SpeakerTurn(2_500, 4_000, 0),
            SpeakerTurn(4_100, 5_000, 1),
            SpeakerTurn(5_200, 6_000, 0),
            SpeakerTurn(9_000, 10_000, 0),
        ]  # fmt: skip
    )

    assert merged == [
        SpeakerTurn(0, 4_000, 0),
        SpeakerTurn(4_100, 5_000, 1),
        SpeakerTurn(5_200, 6_000, 0),
        SpeakerTurn(9_000, 10_000, 0),  # 3 s later: a new turn
    ]


def test_cuts_are_padded_clamped_and_long_turns_split() -> None:
    pcm = noise(80)
    pcm[50 * SAMPLE_RATE : 50 * SAMPLE_RATE + SAMPLE_RATE // 2] = 0  # a pause at 50 s

    cuts = turns.plan_cuts([SpeakerTurn(0, 5_000, 0), SpeakerTurn(25_000, 80_000, 1)], pcm)

    assert (cuts[0].start_ms, cuts[0].end_ms) == (0, 5_200)  # clamped at 0
    long_cuts = [c for c in cuts if c.speaker == 1]
    assert len(long_cuts) >= 2
    assert all(c.turn_end_ms - c.turn_start_ms <= turns.MAX_CUT_MS for c in long_cuts)
    assert 50_000 <= long_cuts[0].turn_end_ms <= 50_500  # split in the pause
    assert long_cuts[-1].end_ms == 80_000  # clamped at the end
    # Unpadded pieces tile the turn exactly.
    assert long_cuts[0].turn_start_ms == 25_000
    assert all(
        a.turn_end_ms == b.turn_start_ms for a, b in zip(long_cuts, long_cuts[1:], strict=False)
    )


class EchoTranscriber:
    """Says one segment from 0.2 s to the end of whatever cut it hears."""

    model_name = "fake"

    def __init__(self) -> None:
        self.calls: list[float] = []

    def transcribe(self, audio: BinaryIO) -> AsrResult:
        pcm = turns.decode(audio)
        seconds = len(pcm) / SAMPLE_RATE
        self.calls.append(seconds)
        text = f"cut{len(self.calls)}"
        return AsrResult("hi", 0.9, int(seconds * 1000),
                         [AsrSegment(200, int(seconds * 1000), text, None, -0.1, 0.0)])  # fmt: skip


def test_each_cut_is_transcribed_alone_and_shifted_back() -> None:
    pcm = noise(10)
    cuts = turns.plan_cuts([SpeakerTurn(1_000, 3_000, 0), SpeakerTurn(6_000, 9_000, 1)], pcm)
    model = EchoTranscriber()

    asr, labels = turns.transcribe_turns(model, pcm, cuts)

    assert len(model.calls) == 2
    assert [s.start_ms for s in asr.segments] == [800 + 200, 5_800 + 200]
    assert [s.text for s in asr.segments] == ["cut1", "cut2"]
    assert labels == [SpeakerTurn(1_000, 3_000, 0), SpeakerTurn(6_000, 9_000, 1)]
    assert asr.duration_ms == 10_000


def test_wav_round_trip() -> None:
    pcm = noise(1)
    assert np.array_equal(turns.decode(io.BytesIO(turns.wav_bytes(pcm).read())), pcm)

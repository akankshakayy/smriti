"""Enrollment quality checks (10.12 follow-up): speech seconds, loudness, clipping and
background noise, each with a plain reason. Synthetic signals only."""

import numpy as np
import pytest

from smriti_backend.settings import get_settings
from smriti_worker.voiceprint import judge, measure

RATE = 16_000
rng = np.random.default_rng(7)


def tone(seconds: float, amplitude: float) -> np.ndarray:
    t = np.arange(int(seconds * RATE)) / RATE
    return np.clip(amplitude * np.sin(2 * np.pi * 220 * t), -32768, 32767).astype(np.int16)


def noise(seconds: float, amplitude: float) -> np.ndarray:
    return (amplitude * rng.uniform(-1, 1, int(seconds * RATE))).astype(np.int16)


def talk(
    words: int, amplitude: float, gap_noise: float
) -> tuple[np.ndarray, list[tuple[int, int]]]:
    """`words` one-second "words" with 0.4 s pauses holding background noise; the
    spans are where the words are (what the voice detector would find)."""
    parts, spans, at = [], [], 0
    for _ in range(words):
        word = tone(1.0, amplitude)
        parts += [word, noise(0.4, gap_noise)]
        spans.append((at, at + len(word)))
        at += len(word) + int(0.4 * RATE)
    return np.concatenate(parts), spans


@pytest.fixture
def settings():  # noqa: ANN201
    get_settings.cache_clear()
    return get_settings().model_copy(update={"voice_enroll_min_speech_seconds": 30})


def test_a_clear_recording_is_accepted(settings) -> None:  # noqa: ANN001
    pcm, spans = talk(35, 8000, 30)
    m = measure(pcm, spans)
    assert m["speech_seconds"] == 35.0
    assert m["level_dbfs"] == pytest.approx(-15.2, abs=0.3)
    assert m["clipping"] == 0.0
    assert m["snr_db"] is not None and m["snr_db"] > 40
    assert judge(m, settings) == ("accepted", None)


def test_too_short(settings) -> None:  # noqa: ANN001
    pcm, spans = talk(12, 8000, 30)
    quality, reason = judge(measure(pcm, spans), settings)
    assert quality == "too_short"
    assert reason is not None and reason.startswith("Too short: we heard about 12 s")


def test_too_quiet(settings) -> None:  # noqa: ANN001
    pcm, spans = talk(35, 200, 2)
    quality, reason = judge(measure(pcm, spans), settings)
    assert quality == "too_quiet" and reason is not None and reason.startswith("Too quiet")


def test_too_loud_when_clipped(settings) -> None:  # noqa: ANN001
    pcm, spans = talk(35, 60_000, 30)  # far over full scale: flattened peaks
    m = measure(pcm, spans)
    assert m["clipping"] > 0.3
    quality, reason = judge(m, settings)
    assert quality == "too_loud" and reason is not None and "distorted" in reason


def test_too_noisy(settings) -> None:  # noqa: ANN001
    pcm, spans = talk(35, 8000, 4000)
    m = measure(pcm, spans)
    assert m["snr_db"] is not None and m["snr_db"] < 15
    quality, reason = judge(m, settings)
    assert quality == "too_noisy" and reason is not None and reason.startswith("Too noisy")


def test_noise_is_not_measured_without_pauses(settings) -> None:  # noqa: ANN001
    pcm = tone(35, 8000)
    m = measure(pcm, [(0, len(pcm))])
    assert m["noise_dbfs"] is None and m["snr_db"] is None
    assert judge(m, settings)[0] == "accepted"


def test_nothing_heard() -> None:
    m = measure(noise(3, 5), [])
    assert m["speech_seconds"] == 0.0 and m["snr_db"] is None

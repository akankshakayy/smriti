"""Faint voices (plan 10.21), synthetic signals: a quiet turn is brought up to the
target (at most by the maximum gain, never past 0.95 of full scale), a loud one is
left alone, and a line's level ignores the pauses between words."""

import numpy as np

from smriti_worker.loudness import PEAK_LIMIT, SILENT, level_dbfs, normalize

RATE = 16_000


def tone(seconds: float, amplitude: float) -> np.ndarray:
    t = np.arange(int(seconds * RATE)) / RATE
    return (amplitude * np.sin(2 * np.pi * 200 * t)).astype(np.int16)


def test_a_quiet_turn_is_brought_up_to_the_target() -> None:
    quiet = tone(2, 300)  # RMS 212: about -43.8 dBFS
    assert -44.5 < level_dbfs(quiet) < -43
    louder = normalize(quiet, -20, 30)
    assert -21 < level_dbfs(louder) < -19


def test_the_gain_is_limited_and_never_clips() -> None:
    quiet = tone(2, 300)
    assert -34.5 < level_dbfs(normalize(quiet, -20, 10)) < -33  # at most +10 dB
    spiky = quiet.copy()
    spiky[100] = 20000  # one loud click: the peak limit wins
    out = normalize(spiky, -20, 30)
    assert np.max(np.abs(out.astype(int))) <= PEAK_LIMIT * 32767 + 1


def test_a_loud_turn_is_left_alone() -> None:
    loud = tone(2, 12000)
    assert normalize(loud, -20, 20) is loud
    assert level_dbfs(np.zeros(0, dtype=np.int16)) == SILENT


def test_pauses_do_not_make_a_line_look_quieter() -> None:
    speech = tone(1, 3000)
    with_pauses = np.concatenate([speech, np.zeros(RATE // 4, dtype=np.int16), speech])
    assert abs(level_dbfs(with_pauses) - level_dbfs(speech)) < 1.5

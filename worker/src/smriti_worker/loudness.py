"""Loudness of speech (plan 10.21): bring a faint speaker's turn up before it is
transcribed, and measure how loud each transcript line was.

Levels are RMS in dBFS over the louder 70% of 50 ms frames, so the pauses between
words do not make a line look quieter than its speech was.
"""

import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

SAMPLE_RATE = 16_000
FRAME = SAMPLE_RATE // 20  # 50 ms
FULL_SCALE = 32767.0
PEAK_LIMIT = 0.95
SILENT = -100.0


def level_dbfs(samples: "np.ndarray") -> float:
    """The speech level of int16 samples, dBFS (SILENT for nothing)."""
    import numpy as np

    if not len(samples):
        return SILENT
    x = samples.astype("float64") / FULL_SCALE
    n = max(1, len(x) // FRAME)
    frames = x[: n * FRAME].reshape(n, -1) if len(x) >= FRAME else x.reshape(1, -1)
    power = np.sort(np.mean(frames**2, axis=1))
    loud = power[int(len(power) * 0.3) :] if len(power) > 3 else power
    mean = float(np.mean(loud))
    return round(10 * math.log10(mean), 1) if mean > 0 else SILENT


def normalize(samples: "np.ndarray", target_dbfs: float, max_gain_db: float) -> "np.ndarray":
    """`samples` brought up to `target_dbfs` (never down, by at most `max_gain_db`,
    the peak kept at PEAK_LIMIT of full scale). Returns int16."""
    import numpy as np

    level = level_dbfs(samples)
    if level <= SILENT or level >= target_dbfs:
        return samples
    gain_db = min(target_dbfs - level, max_gain_db)
    gain = 10 ** (gain_db / 20)
    peak = float(np.max(np.abs(samples.astype("float64")))) or 1.0
    gain = min(gain, PEAK_LIMIT * FULL_SCALE / peak)
    if gain <= 1.0:
        return samples
    return np.clip(samples.astype("float64") * gain, -FULL_SCALE, FULL_SCALE).astype(np.int16)

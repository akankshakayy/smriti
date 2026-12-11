"""Single-channel dereverberation by weighted prediction error (WPE; Nakatani et al.,
2010; Yoshioka & Nakatani, 2012), for the room-microphone trial in plan 10.59.

Late reverberation is predicted, per frequency, from the frames `DELAY` to
`DELAY + TAPS` before, and subtracted; the prediction filter is fitted by iteratively
re-weighted least squares with the current estimate's power as the weights. Plain
NumPy (no new dependency); used only by the voice diagnosis, never on stored audio.
"""

from __future__ import annotations

import numpy as np

FFT = 512
HOP = 128
TAPS = 10
DELAY = 3
ITERATIONS = 3
EPS = 1e-10


def _stft(x: np.ndarray) -> np.ndarray:
    window = np.hanning(FFT + 1)[:-1]
    pad = np.pad(x, (FFT // 2, FFT // 2 + FFT))
    frames = 1 + (len(pad) - FFT) // HOP
    idx = np.arange(FFT)[None, :] + HOP * np.arange(frames)[:, None]
    return np.fft.rfft(pad[idx] * window, axis=1).T  # (freq, time)


def _istft(spec: np.ndarray, length: int) -> np.ndarray:
    window = np.hanning(FFT + 1)[:-1]
    frames = spec.shape[1]
    out = np.zeros(FFT + HOP * (frames - 1))
    norm = np.zeros_like(out)
    pieces = np.fft.irfft(spec.T, n=FFT, axis=1) * window
    for t in range(frames):
        out[t * HOP : t * HOP + FFT] += pieces[t]
        norm[t * HOP : t * HOP + FFT] += window**2
    out /= np.where(norm > 1e-8, norm, 1.0)
    return out[FFT // 2 : FFT // 2 + length]


def wpe(
    spec: np.ndarray, taps: int = TAPS, delay: int = DELAY, iterations: int = ITERATIONS
) -> np.ndarray:
    """Dereverberated STFT (freq, time) of one channel."""
    freqs, frames = spec.shape
    # Delayed taps: past[f, t, k] = spec[f, t - delay - k] (zero before the start).
    past = np.zeros((freqs, frames, taps), dtype=spec.dtype)
    for k in range(taps):
        shift = delay + k
        if shift < frames:
            past[:, shift:, k] = spec[:, : frames - shift]
    out = spec
    for _ in range(iterations):
        weight = 1.0 / np.maximum(np.abs(out) ** 2, EPS)  # (freq, time)
        weighted = past * weight[..., None]
        corr = np.einsum("ftk,ftl->fkl", weighted, past.conj())
        cross = np.einsum("ftk,ft->fk", weighted, spec.conj())
        corr += EPS * np.eye(taps)[None]
        filt = np.linalg.solve(corr, cross[..., None])[..., 0]  # (freq, taps)
        out = spec - np.einsum("fk,ftk->ft", filt.conj(), past)
    return out


def dereverberate(pcm: np.ndarray) -> np.ndarray:
    """int16 16 kHz samples in, int16 out (same length)."""
    if len(pcm) < FFT:
        return pcm
    x = pcm.astype(np.float64) / 32768.0
    y = _istft(wpe(_stft(x)), len(x))
    return np.clip(np.round(y * 32768.0), -32768, 32767).astype(np.int16)

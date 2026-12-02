"""Speech enhancement trial (plan 10.21): DeepFilterNet before transcription, and the
numbers that say whether it helps. Evaluation only until adopted
(`SPEECH_ENHANCEMENT=deepfilternet`): DeepFilterNet needs NumPy 1.x, so it lives in a
separate environment on the host, not in the production worker's.

Numbers, never text: words captured, the share of words in immediate repetitions
(a model looping on noise), and agreement between two transcripts (1 - word error
rate on cross-script keys)."""

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from smriti_backend.textnorm import romanized

if TYPE_CHECKING:
    import numpy as np

SAMPLE_RATE = 16_000
_WORD = re.compile(r"\w+", re.UNICODE)


def words(text: str) -> list[str]:
    """Cross-script word keys (Devanagari and Roman spellings compare equal)."""
    return [w for w in _WORD.findall(romanized(text).lower()) if w]


def repetition_share(text: str, n: int = 3) -> float:
    """Share of words inside an immediately repeated n-gram (`a b c a b c`)."""
    w = words(text)
    if len(w) < 2 * n:
        return 0.0
    hit = [False] * len(w)
    for i in range(len(w) - 2 * n + 1):
        if w[i : i + n] == w[i + n : i + 2 * n]:
            for j in range(i, i + 2 * n):
                hit[j] = True
    return round(sum(hit) / len(w), 4)


def _distance(a: Sequence[str], b: Sequence[str]) -> int:
    previous = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (x != y)))
        previous = current
    return previous[-1]


def agreement(reference: str, hypothesis: str) -> float | None:
    """1 - word error rate of `hypothesis` against `reference` (None: no reference)."""
    ref, hyp = words(reference), words(hypothesis)
    if not ref:
        return None
    return round(1 - _distance(ref, hyp) / len(ref), 4)


def summary(text: str, reference: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"words": len(words(text)), "repetition_share": repetition_share(text)}
    if reference is not None:
        out["agreement"] = agreement(reference, text)
    return out


class Enhancer:
    """DeepFilterNet 3 on the CPU: 16 kHz in, 16 kHz out (it works at 48 kHz)."""

    def __init__(self) -> None:
        from df.enhance import init_df

        self._model, self._state, _ = init_df()

    def __call__(self, pcm: "np.ndarray") -> "np.ndarray":
        import numpy as np
        import torch
        import torchaudio
        from df.enhance import enhance

        if not len(pcm):
            return pcm
        sr = self._state.sr()
        audio = torch.from_numpy(pcm.astype("float32") / 32768.0).unsqueeze(0)
        up = torchaudio.functional.resample(audio, SAMPLE_RATE, sr)
        clean = enhance(self._model, self._state, up)
        down = torchaudio.functional.resample(clean, sr, SAMPLE_RATE).squeeze(0).numpy()
        return np.clip(down * 32768.0, -32768, 32767).astype(np.int16)[: len(pcm)]

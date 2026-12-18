"""Clips for voice evals whose models run on the R730 host (plan 10.60).

The app plans in milliseconds, without audio: a clip is a list of spans
`[track index, start_ms, end_ms]` joined in the given order. The host renders the
clips from its decoded tracks and embeds them. Two kinds:

- plain `{"k": key, "s": spans, "q": bool}`: the joined audio; with `q`, only if it
  passes the level / clipping check (`key_eval.quality_ok`'s bars);
- voice `{"k": key, "v": spans}`: one voice's clean pieces (10.58): pieces fainter
  than `low_audio_dbfs` are left out (their indices returned), then the whole (longest pieces first,
  up to `max_seconds`) and sub-segments (time order, `piece_seconds`, at most
  `max_pieces`) as production's `SpeakerAudio.speech` / `pieces` make them; vectors
  `key` and `key/0`, `key/1`, ...

Keys are opaque (`t12`, `c3`, ...): the host never learns whose speech a clip is.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np

SAMPLE_RATE = 16_000
PER_MS = SAMPLE_RATE // 1000
Span = list[int]  # [track index, start_ms, end_ms]


# --- the app: span arithmetic ---------------------------------------------------------------


def total_ms(spans: Sequence[Span]) -> int:
    return sum(max(0, e - s) for _t, s, e in spans)


def take(spans: Sequence[Span], limit_ms: int | None) -> list[Span]:
    """The spans in order, cut once `limit_ms` is reached."""
    out: list[Span] = []
    left = limit_ms
    for t, s, e in spans:
        if e <= s:
            continue
        if left is not None:
            if left <= 0:
                break
            e = min(e, s + left)
            left -= e - s
        out.append([t, s, e])
    return out


def slice_ms(spans: Sequence[Span], start: int, end: int) -> list[Span]:
    """The stretch [start, end) of the joined spans (offsets in joined time)."""
    out: list[Span] = []
    pos = 0
    for t, s, e in spans:
        n = e - s
        if n <= 0:
            continue
        lo, hi = max(start, pos), min(end, pos + n)
        if lo < hi:
            out.append([t, s + lo - pos, s + hi - pos])
        pos += n
        if pos >= end:
            break
    return out


def windows(spans: Sequence[Span], size_ms: int, min_ms: int) -> list[list[Span]]:
    """The joined spans cut into windows of `size_ms`; a shorter tail is kept only
    when it is at least `min_ms`."""
    total = total_ms(spans)
    out = []
    for start in range(0, total, size_ms):
        end = min(total, start + size_ms)
        if end - start >= min_ms:
            out.append(slice_ms(spans, start, end))
    return out


def pieces(spans: Sequence[Span], piece_ms: int, max_pieces: int) -> list[list[Span]]:
    """Sub-segments as `SpeakerAudio.pieces` cuts them: time order, `piece_ms` each, a
    tail shorter than half dropped, at most `max_pieces` spread evenly."""
    cuts = windows(sorted(spans, key=lambda x: (x[1], x[0])), piece_ms, piece_ms // 2)
    if len(cuts) > max_pieces:
        step = len(cuts) / max_pieces
        cuts = [cuts[int(i * step)] for i in range(max_pieces)]
    return cuts


def longest_first(spans: Sequence[Span], limit_ms: int) -> list[Span]:
    """As `SpeakerAudio.speech`: longest spans first, up to `limit_ms`."""
    return take(sorted(spans, key=lambda x: x[2] - x[1], reverse=True), limit_ms)


# --- the host: rendering and embedding ------------------------------------------------------


def render(tracks: Sequence[np.ndarray], spans: Sequence[Span]) -> np.ndarray | None:
    parts = []
    for t, s, e in spans:
        if 0 <= t < len(tracks):
            part = tracks[t][s * PER_MS : e * PER_MS]
            if len(part):
                parts.append(np.asarray(part))
    return np.concatenate(parts) if parts else None


def quality_ok(pcm: np.ndarray, min_level_dbfs: float, max_clipping: float,
               min_ms: int) -> bool:  # fmt: skip
    """`key_eval.quality_ok` with its bars given (the host has no app settings)."""
    if pcm is None or len(pcm) < min_ms * PER_MS:
        return False
    x = pcm.astype(np.float32) / 32768.0 if pcm.dtype == np.int16 else pcm.astype(np.float32)
    rms = float(np.sqrt(np.mean(x * x))) or 1e-9
    clipping = float(np.mean(np.abs(x) >= 0.999))
    return 20 * math.log10(rms) >= min_level_dbfs and clipping <= max_clipping


def embed_group(
    clips: Sequence[dict[str, Any]],
    tracks: Sequence[np.ndarray],
    embed: Callable[[np.ndarray], np.ndarray | None],
    work: dict[str, Any],
) -> tuple[list[str], list[np.ndarray], dict[str, dict[str, Any]]]:
    """(keys, vectors, numbers per clip) for one model and preprocessing."""
    from smriti_worker.loudness import level_dbfs

    keys: list[str] = []
    vectors: list[np.ndarray] = []
    features: dict[str, dict[str, Any]] = {}

    def put(key: str, pcm: np.ndarray | None) -> None:
        v = embed(pcm) if pcm is not None and len(pcm) else None
        if v is not None:
            keys.append(key)
            vectors.append(np.asarray(v, dtype=np.float32))

    q = work.get("quality") or {}
    for clip in clips:
        key = str(clip["k"])
        if "v" in clip:
            kept, faint = [], []
            for i, (t, s, e) in enumerate(clip["v"]):
                pcm = render(tracks, [[t, s, e]])
                if pcm is not None and level_dbfs(pcm) < float(work["low_audio_dbfs"]):
                    faint.append(i)  # its index: the app knows the times
                else:
                    kept.append([t, s, e])
            features[key] = {"faint": faint,
                             "clean_seconds": round(total_ms(kept) / 1000, 3)}  # fmt: skip
            if not kept:
                continue
            put(key, render(tracks, longest_first(kept, int(work["max_seconds"] * 1000))))
            cut = pieces(kept, int(work["piece_seconds"] * 1000), int(work["max_pieces"]))
            for i, piece in enumerate(cut):
                features[f"{key}/{i}"] = {"seconds": round(total_ms(piece) / 1000, 3)}
                put(f"{key}/{i}", render(tracks, piece))
            continue
        pcm = render(tracks, clip["s"])
        if clip.get("q") and not quality_ok(
            pcm,  # type: ignore[arg-type]
            float(q.get("min_level_dbfs", -60.0)),
            float(q.get("max_clipping", 1.0)),
            int(q.get("min_ms", 0)),
        ):
            features[key] = {"ok": 0}
            continue
        put(key, pcm)
    return keys, vectors, features


def pack(vectors: Sequence[np.ndarray]) -> tuple[bytes, int]:
    if not vectors:
        return b"", 0
    m = np.stack([np.asarray(v, dtype="<f4") for v in vectors])
    return m.tobytes(), int(m.shape[1])


def unpack(raw: bytes, rows: int, dim: int) -> np.ndarray:
    if not rows or not dim:
        return np.zeros((0, max(dim, 1)), dtype=np.float64)
    return np.frombuffer(raw, dtype="<f4").reshape(rows, dim).astype(np.float64)


# --- the app: reading a scored job's parts ------------------------------------------------


class Parts:
    """The host's parts of one job, in memory only (read once, then deleted)."""

    def __init__(self, blobs: Sequence[bytes]) -> None:
        import base64
        import json

        self.vectors: dict[tuple[str, str], dict[str, np.ndarray]] = {}
        self.cohort: dict[str, np.ndarray] = {}
        self.features: dict[tuple[str, str], dict[str, Any]] = {}
        self.metrics: dict[str, dict[str, Any]] = {}
        for blob in blobs:
            p = json.loads(blob)
            model, pre, dim = p["model"], p.get("pre", "none"), int(p.get("dim") or 0)
            m = unpack(base64.b64decode(p.get("vectors") or ""), len(p["keys"]), dim)
            self.vectors[(model, pre)] = {k: m[i] for i, k in enumerate(p["keys"])}
            if p.get("cohort_rows"):
                self.cohort[model] = unpack(
                    base64.b64decode(p["cohort"]), int(p["cohort_rows"]), dim
                )
            self.features[(model, pre)] = p.get("features") or {}
            if p.get("metrics"):
                self.metrics.setdefault(model, {}).update(p["metrics"])

    def models(self) -> list[str]:
        return list(dict.fromkeys(m for m, _ in self.vectors))

    def pres(self, model: str) -> list[str]:
        return [p for m, p in self.vectors if m == model]

    def get(self, model: str, pre: str, key: str) -> np.ndarray | None:
        return self.vectors.get((model, pre), {}).get(key)


def score_job(sessions: Any, storage: Any, settings: Any, embed_job_id: str) -> dict[str, Any]:  # noqa: ANN401
    """The scoring stage: the parts are read and deleted (one transaction), then the
    eval that planned the job scores them in memory."""
    import uuid

    from smriti_backend.voice_host import service
    from smriti_worker import voice_diag, voice_eval

    with sessions.begin() as db:
        job, blobs = service.read_parts(db, storage, settings, uuid.UUID(embed_job_id))
        data = dict(job.payload)
    parts = Parts(blobs)
    del blobs
    module = {voice_diag.STAGE: voice_diag, voice_eval.STAGE: voice_eval}.get(
        str(data.get("purpose"))
    )
    if module is None:
        raise LookupError("unknown voice embed purpose")
    return dict(module.score(sessions, storage, settings, data, parts))

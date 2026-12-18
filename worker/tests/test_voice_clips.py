"""The voice host's clip arithmetic and packing (plan 10.60): times only go to the
host, vectors come back as float32 and are read in memory. Synthetic signals only."""

import json
from typing import Any

import numpy as np

from smriti_worker import voice_clips
from smriti_worker.voice_clips import Parts, embed_group, pack, pieces, take, unpack, windows

RATE = voice_clips.SAMPLE_RATE


def test_take_windows_and_pieces_only_cut_inside_spans() -> None:
    spans = [[0, 0, 4000], [1, 10_000, 16_000]]
    assert voice_clips.total_ms(take(spans, 6000)) == 6000
    assert take(spans, None) == spans
    w = windows(spans, 5000, 2500)
    assert [voice_clips.total_ms(x) for x in w] == [5000, 5000]  # a 0 s tail is dropped
    assert all(t in (0, 1) for x in w for t, _s, _e in x)
    p = pieces(spans, 3000, 2)
    assert len(p) == 2 and all(voice_clips.total_ms(x) == 3000 for x in p)


def test_faint_spans_are_named_by_index_and_left_out() -> None:
    t = np.arange(RATE * 4) / RATE
    loud = (np.sin(2 * np.pi * 220 * t) * 8000).astype(np.int16)
    faint = (loud / 400).astype(np.int16)
    tracks = [np.concatenate([loud, faint])]
    seen: list[int] = []

    def embed(pcm: np.ndarray) -> np.ndarray:
        seen.append(len(pcm))
        return np.ones(3)

    work = {"low_audio_dbfs": -40, "max_seconds": 60, "piece_seconds": 2, "max_pieces": 4}
    keys, vectors, features = embed_group(
        [{"k": "v0", "v": [[0, 0, 4000], [0, 4000, 8000]]}], tracks, embed, work
    )
    assert features["v0"] == {"faint": [1], "clean_seconds": 4.0}
    assert keys == ["v0", "v0/0", "v0/1"] and len(vectors) == 3
    assert seen[0] == RATE * 4  # only the loud span is embedded


def test_parts_unpack_vectors_by_model_preprocessing_and_key() -> None:
    v = [np.array([1, 0, 0], np.float32), np.array([0, 1, 0], np.float32)]
    raw, dim = pack(v)
    assert dim == 3 and np.allclose(unpack(raw, 2, 3), np.stack(v))
    import base64

    body: dict[str, Any] = {
        "model": "m", "pre": "none", "keys": ["a", "b"], "dim": 3,
        "vectors": base64.b64encode(raw).decode(), "cohort_rows": 1,
        "cohort": base64.b64encode(pack([v[0]])[0]).decode(),
        "features": {"a": {"ok": 1}}, "metrics": {"peak_mb": 900.0},
    }  # fmt: skip
    parts = Parts([json.dumps(body).encode()])
    assert parts.models() == ["m"] and parts.pres("m") == ["none"]
    assert np.allclose(parts.get("m", "none", "b"), v[1])
    assert parts.get("m", "none", "missing") is None
    assert parts.cohort["m"].shape == (1, 3)
    assert parts.metrics["m"]["peak_mb"] == 900.0

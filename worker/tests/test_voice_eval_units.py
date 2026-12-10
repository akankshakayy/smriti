"""The open-set voice eval's arithmetic (plans 10.43-10.45). Synthetic numbers only."""

import uuid
from typing import Any

import numpy as np
import pytest

from smriti_worker.voice_eval import (
    Scorer,
    calibrate,
    cluster_stats,
    equal_error_rate,
    summarize_counts,
    unit,
)

A, B = uuid.uuid4(), uuid.uuid4()


def test_cluster_stats_find_mixed_clusters_and_split_people() -> None:
    pieces = [
        ("p1", "c1", 60.0),
        ("p2", "c1", 20.0),  # p2 holds 25% of c1: two people in it
        ("p2", "c2", 100.0),  # most of p2 is in c2 (c1 holds under 20%: not split)
        ("p3", "c3", 30.0),
        ("p3", "c4", 30.0),  # p3 is split across c3 and c4
        (None, "c5", 3.0),  # too short to count as a cluster
    ]
    assert cluster_stats(pieces) == {
        "clusters": 4,
        "people": 3,
        "mixed_clusters": 1,
        "split_people": 1,
    }


def test_count_summary_reports_relative_error() -> None:
    rows = [
        {"clusters": 3, "people": 2, "mixed_clusters": 0, "split_people": 1},
        {"clusters": 18, "people": 20, "mixed_clusters": 2, "split_people": 0},
    ]
    out = summarize_counts(rows)
    assert out["count_error"] == [1, -2]
    assert out["mean_abs_relative_error"] == round((0.5 + 0.1) / 2, 3)


def test_as_norm_rejects_a_voice_that_resembles_everyone() -> None:
    a, b = unit(np.array([1.0, 0.0, 0.0, 0.0])), unit(np.array([0.0, 1.0, 0.0, 0.0]))
    rng = np.random.default_rng(1)
    cohort = unit(rng.standard_normal((200, 4)))
    scorer = Scorer({A: a, B: b}, cohort, top_k=20)
    true = scorer.scores(unit(np.array([0.95, 0.05, 0.1, 0.1])), lambda u: True)
    generic = scorer.scores(unit(np.array([0.6, 0.55, 0.4, 0.4])), lambda u: True)
    assert true[A] > generic[A] + 1.0
    raw = Scorer({A: a, B: b}, None, 0)
    assert raw.scores(a, lambda u: True)[A] == 1.0


def test_calibration_keeps_the_wrong_name_rate_at_or_below_the_target() -> None:
    scored = [(f"u:{A}", {A: 0.8, B: 0.3})] * 50 + [("n:Speaker 9", {A: 0.62, B: 0.2})] * 5
    cal = calibrate(scored, [0.5, 0.6, 0.7], [0.0], 0.02)
    assert cal is not None
    assert (cal["threshold"], cal["wrong"], cal["coverage"]) == (0.7, 0, 1.0)
    assert calibrate(scored, [0.5], [0.0], 0.02) is None


def test_equal_error_rate() -> None:
    scored = [(f"u:{A}", {A: 0.9, B: 0.1}), (f"u:{B}", {A: 0.2, B: 0.8})]
    assert equal_error_rate(scored) == 0.0


def test_run_model_inside_a_daemonic_job_process_measures_inline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A job runs in a daemonic process, which may not start children (the r0045 crash):
    the model is measured in that process instead."""
    import multiprocessing

    from smriti_worker import voice_eval

    def fake_child(name: str, settings: object, meetings: object, queue: Any) -> None:  # noqa: ANN401
        queue.put({"model": name, "eer": 0.1})

    monkeypatch.setattr(voice_eval, "_model_child", fake_child)
    monkeypatch.setattr(multiprocessing.current_process(), "daemon", True, raising=False)
    try:
        out = voice_eval.run_model("m", object(), [])  # type: ignore[arg-type]
    finally:
        monkeypatch.undo()
    assert out["model"] == "m" and out["eer"] == 0.1
    assert out["peak_memory_scope"] == "job process"

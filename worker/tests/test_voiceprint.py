"""Voiceprint arithmetic (plan 10.12): normalised averages and cosine similarity."""

import pytest

from smriti_worker.voiceprint import average, cosine, normalise


def test_normalised_vectors_compare_by_cosine() -> None:
    a, b = normalise([3.0, 4.0]), normalise([4.0, 3.0])
    assert a == pytest.approx([0.6, 0.8])
    assert cosine(a, a) == pytest.approx(1.0)
    assert cosine(a, b) == pytest.approx(0.96)
    assert normalise([0.0, 0.0]) == [0.0, 0.0]


def test_a_running_average_weights_what_it_already_holds() -> None:
    # A voiceprint built from 3 samples moves only a quarter of the way to a new one.
    old, new = [1.0, 0.0], [0.0, 1.0]
    merged = average([old, new], [3.0, 1.0])
    assert merged == pytest.approx(normalise([0.75, 0.25]))
    assert cosine(merged, old) > cosine(merged, new)

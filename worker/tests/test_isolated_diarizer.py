"""10.78: the separation library may end its own process; the worker must not. A stand-in
child ends itself on chosen audio, as sherpa-onnx does."""

import contextlib
import sys
from pathlib import Path

import numpy as np
import pytest

from smriti_backend.settings import Settings
from smriti_worker.diarization import (
    DiarizationCrashedError,
    DiarizationModelMissingError,
    IsolatedDiarizer,
    SpeakerTurn,
)

RATE = 16_000
CHILD = """
import json, os, sys, numpy as np
sys.stdin.buffer.readline()
while line := sys.stdin.buffer.readline():
    n = json.loads(line)["samples"]
    x = np.frombuffer(sys.stdin.buffer.read(4 * n), np.float32)
    if {crash}:
        os._exit(255)
    print(json.dumps({{"turns": [[0, n // 16, 0]]}}), flush=True)
"""


def diarizer(tmp_path: Path, crash: str) -> IsolatedDiarizer:
    for name in ("s.onnx", "e.onnx"):
        (tmp_path / name).write_bytes(b"x")
    d = IsolatedDiarizer(
        Settings(
            diarization_segmentation_model=tmp_path / "s.onnx",
            diarization_embedding_model=tmp_path / "e.onnx",
        )
    )
    d._command = [sys.executable, "-c", CHILD.format(crash=crash)]
    return d


def test_one_process_answers_window_after_window(tmp_path: Path) -> None:
    d = diarizer(tmp_path, "False")
    assert d.turns(np.zeros(RATE)) == [SpeakerTurn(0, 1000, 0)]
    child = d._child
    assert d.turns(np.zeros(2 * RATE)) == [SpeakerTurn(0, 2000, 0)]
    assert d._child is child and d.crashes == 0


def test_silence_after_the_audio_gets_past_a_crash_and_is_cut_off(tmp_path: Path) -> None:
    d = diarizer(tmp_path, "x[-1] != 0")
    assert d.turns(np.ones(3 * RATE)) == [SpeakerTurn(0, 3000, 0)]
    assert d.crashes == 1


def test_halves_when_silence_does_not_help(tmp_path: Path) -> None:
    d = diarizer(tmp_path, "n > 50 * 16000")
    got = d.turns(np.zeros(60 * RATE))
    assert got == [SpeakerTurn(0, 30_000, 0), SpeakerTurn(30_000, 60_000, 1)]


def test_the_worst_seconds_are_still_heard_as_speech(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from smriti_worker import voiceprint

    monkeypatch.setattr(voiceprint, "speech_spans", lambda pcm: [(1600, len(pcm))])
    d = diarizer(tmp_path, "True")
    got = d.turns(np.zeros(20 * RATE))
    assert got == [SpeakerTurn(100, 10_000, 0), SpeakerTurn(10_100, 20_000, 1)]


def test_a_long_recording_fails_with_a_reason_instead_of_wrong_speakers(tmp_path: Path) -> None:
    with pytest.raises(DiarizationCrashedError, match="library stopped"):
        diarizer(tmp_path, "True").turns(np.zeros(601 * RATE))


def test_a_missing_model_is_said_before_anything_starts(tmp_path: Path) -> None:
    d = diarizer(tmp_path, "False")
    (tmp_path / "e.onnx").unlink()
    with pytest.raises(DiarizationModelMissingError):
        d.turns(np.zeros(RATE))
    assert d._child is None


def test_the_real_child_speaks_the_same_language(tmp_path: Path) -> None:
    """The real process, with files that are no models: an answer or an end, never a hang."""
    d = diarizer(tmp_path, "False")
    d._command = [sys.executable, "-m", "smriti_worker.diar_child"]
    with contextlib.suppress(RuntimeError):
        assert isinstance(d.turns(np.zeros(RATE)), list)


def test_what_was_done_about_a_crash_is_reported_with_its_place(tmp_path: Path) -> None:
    d = diarizer(tmp_path, "x[-1] != 0")
    d.turns(np.ones(3 * RATE))
    assert d.take_handled() == [{"start_ms": 0, "end_ms": 3000, "how": "retried"}]
    assert d.take_handled() == []  # reported once
    # 40 s: halves of 20 s, then 10 s; only the third quarter keeps ending the library.
    sound = np.zeros(40 * RATE, np.float32)
    sound[20 * RATE : 30 * RATE] = 0.5
    d = diarizer(tmp_path, "x.any()")
    d.turns(sound)
    assert d.take_handled() == [{"start_ms": 20_000, "end_ms": 30_000, "how": "simple"}]


def test_a_library_that_never_answers_counts_as_a_crash(tmp_path: Path) -> None:
    d = diarizer(tmp_path, "x[-1] != 0 and __import__('time').sleep(60) is None")
    d.PATIENCE_S = 0.5
    assert d.turns(np.ones(RATE // 100)) == [SpeakerTurn(0, 10, 0)]
    assert d.crashes == 1

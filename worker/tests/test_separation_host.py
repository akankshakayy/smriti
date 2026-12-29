"""10.72: a past recording separated as live meetings are today, without transcribing."""

import io
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from smriti_backend.settings import Settings
from smriti_worker.diarization import SpeakerTurn
from smriti_worker.key_audio import device_family, frame_levels, high_share
from smriti_worker.windowed import NoSpeechRecognition, separate

RATE = 16_000
DATA = {"pad_ms": 0, "merge_gap_ms": 500, "max_cut_seconds": 29.5}


class Turns:
    """One turn per 5 s talk, 1 s pauses, found from the samples."""

    model_name = "fake"

    def diarize(self, f, num_speakers=None):  # noqa: ANN001, ANN201
        import wave

        with wave.open(f) as w:
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        loud = np.abs(pcm[: len(pcm) // RATE * RATE].reshape(-1, RATE)).max(axis=1) > 0
        out, start = [], None
        for i, on in enumerate([*loud, False]):
            if on and start is None:
                start = i
            if not on and start is not None:
                out.append(SpeakerTurn(start * 1000, i * 1000, 0))
                start = None
        return out


class Voice:
    model_name = "fake"

    def __init__(self, same: bool) -> None:
        self.same = same

    def embed(self, pcm):  # noqa: ANN001, ANN201
        level = int(np.abs(pcm).max())
        return [1.0, 0.0] if self.same or level < 5000 else [0.0, 1.0]


def test_two_people_are_kept_apart_across_live_windows() -> None:
    talk = [np.full(5 * RATE, 3000 if i % 2 else 9000, np.int16) for i in range(24)]
    pcm = np.concatenate([np.concatenate([t, np.zeros(RATE, np.int16)]) for t in talk])
    settings = Settings(
        live_window_seconds=60, live_cluster_threshold=0.5, indic_worker_loudness_target_dbfs=None
    )
    eng = SimpleNamespace(
        settings=settings, asr=NoSpeechRecognition(), diarizer=Turns(),
        voices=Voice(same=True), separation=Voice(same=False),
    )  # fmt: skip
    turns = separate(eng, pcm, "mic", DATA, None, lambda: None)
    assert len(turns) == 24 and {t[2] for t in turns} == {0, 1}
    assert [t[2] for t in turns[:4]] == [0, 1, 0, 1]
    assert turns[-1][1] == 24 * 6000 - 1000  # times are the recording's


def test_only_device_families_are_kept() -> None:
    chrome = "Mozilla/5.0 (Windows NT 10.0; Win64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
    assert device_family(chrome) == {"system": "Windows", "browser": "Chrome", "kind": "computer"}
    phone = "Mozilla/5.0 (Linux; Android 14; X) Chrome/131.0 Mobile Safari/537.36"
    assert device_family(phone)["kind"] == "phone"
    assert device_family(None)["kind"] == "unknown"


def test_levels_and_dullness() -> None:
    t = np.arange(RATE) / RATE
    low = (8000 * np.sin(2 * np.pi * 300 * t)).astype(np.int16)
    high = (8000 * np.sin(2 * np.pi * 5000 * t)).astype(np.int16)
    assert abs(float(frame_levels(low).mean()) + 15.3) < 0.5
    assert high_share(low) < 0.01 < 0.9 < high_share(high)


def test_uploads_separation_goes_back_under_its_own_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """10.73: the stage says which way a recording is separated."""
    from smriti_worker import indic_worker, separation_host

    class Beat:
        def __init__(self, *_a: object) -> None: ...
        def start(self) -> None: ...
        def end(self) -> None: ...
        def check(self) -> None: ...

    sent: dict[str, Any] = {}

    class Client:
        def download(self, _job: object, _track: str, path: Path) -> None:
            out = io.BytesIO()
            with wave.open(out, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes(np.full(3 * RATE, 3000, np.int16).tobytes())
            path.write_bytes(out.getvalue())

        def diarization(self, _job: object, model: str, turns: dict, metrics: dict) -> None:
            sent.update(model=model, turns=turns, metrics=metrics)

    monkeypatch.setattr(indic_worker, "Heartbeat", Beat)
    job = SimpleNamespace(
        id="1", data={"tracks": [{"track_id": "t", "source": "mic"}], "meeting_type": "in_room"}
    )
    eng = SimpleNamespace(whole=Turns())
    assert separation_host.run_job(job, Client(), eng, separation_host.BATCH_STAGE) == "done"
    assert sent["model"] == "smriti/batch" and sent["turns"] == {"mic": [[0, 3000, 0]]}
    assert sent["metrics"]["audio_seconds"] == 3.0


def test_whole_recordings_can_be_separated_window_by_window(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """10.73: DIARIZATION_METHOD=windowed keeps two people apart in an upload, with the
    target used only when fewer voices were found."""
    from smriti_worker import windowed
    from smriti_worker.diarization import SherpaOnnxDiarizer
    from smriti_worker.indic_live import wav_bytes

    settings = Settings(
        diarization_method="windowed", live_cluster_model=tmp_path / "cam.onnx",
        indic_worker_merge_gap_ms=500,
    )  # fmt: skip
    diarizer = windowed.build_diarizer(settings)
    assert isinstance(diarizer, windowed.WindowedDiarizer)
    assert diarizer.model_name.endswith("+windowed:cam")
    assert isinstance(windowed.build_diarizer(Settings()), SherpaOnnxDiarizer)
    diarizer._engines.diarizer, diarizer._engines.voices = Turns(), Voice(same=False)
    talk = [np.full(5 * RATE, 3000 if i % 2 else 9000, np.int16) for i in range(24)]
    pcm = np.concatenate([np.concatenate([t, np.zeros(RATE, np.int16)]) for t in talk])
    turns = diarizer.diarize(wav_bytes(pcm))
    assert len(turns) == 24 and [t.speaker for t in turns[:4]] == [0, 1, 0, 1]
    assert {t.speaker for t in diarizer.diarize(wav_bytes(pcm), 2)} == {0, 1}

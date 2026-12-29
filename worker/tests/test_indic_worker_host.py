"""The Indic worker on the host (10.17), with fake models and a fake app: speaker
turns are merged and cut to at most 29.5 s including 200 ms padding, every cut is
transcribed with its speaker, one embedding per speaker goes back (never for the
online mic, "Me"), a stop from the app abandons the job within one cut, and the
audio is deleted whatever happens."""

import io
import types
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from smriti_backend.settings import get_settings
from smriti_worker import indic_worker
from smriti_worker.asr import AsrSegment
from smriti_worker.diarization import SpeakerTurn

RATE = 16_000


def wav(seconds: float) -> bytes:
    t = np.arange(int(seconds * RATE)) / RATE
    pcm = (8000 * np.sin(2 * np.pi * 220 * t)).astype(np.int16)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())
    return out.getvalue()


# 0-40 s speaker 0 (one long turn), 40-41 s speaker 1, 41.5-50 s speaker 0 again.
TURNS = [SpeakerTurn(0, 40_000, 0), SpeakerTurn(40_000, 41_000, 1), SpeakerTurn(41_500, 50_000, 0)]


class FakeAsr:
    model_name = "indic-transcribe:fake"

    def __init__(self) -> None:
        self.cuts: list[tuple[int, int]] = []

    def _decode_piece(self, piece: Any, offset: int, depth: int) -> list[AsrSegment]:  # noqa: ANN401
        start = offset * 1000 // RATE
        end = start + len(piece) * 1000 // RATE
        self.cuts.append((start, end))
        return [AsrSegment(start, end, f"words {len(self.cuts)}", "hi", None, None)]


class FakeDiarizer:
    model_name = "sherpa-onnx:fake"

    def diarize(self, audio: Any) -> list[SpeakerTurn]:  # noqa: ANN401
        return TURNS


class FakeVoices:
    model_name = "sherpa-onnx:fake-emb"

    def embed(self, pcm: Any) -> list[float]:  # noqa: ANN401
        return [0.1] * 8


class Engines:
    def __init__(self) -> None:
        self.settings = get_settings().model_copy(update={"speaker_match_min_seconds": 0.5})
        self.asr, self.diarizer, self.voices = FakeAsr(), FakeDiarizer(), FakeVoices()
        self.whole = self.diarizer


class FakeClient:
    base_url = "http://127.0.0.1:9"  # the heartbeat process gets nothing there; no matter
    token = "t"

    def __init__(self, stop_after_beats: int | None = None) -> None:
        self.sent: dict[str, Any] | None = None
        self.failed: str | None = None
        self.folders: list[Path] = []

    def download(self, job: Any, track_id: str, to: Path) -> None:  # noqa: ANN401
        self.folders.append(to.parent)
        to.write_bytes(wav(50))

    def heartbeat(self, job: Any) -> bool:  # noqa: ANN401
        return True

    def result(self, job: Any, body: dict[str, Any]) -> None:  # noqa: ANN401
        self.sent = body

    def fail(self, job: Any, error: str, retryable: bool) -> None:  # noqa: ANN401
        self.failed = error


def job(meeting_type: str = "in_room") -> indic_worker.Job:
    return indic_worker.Job(
        {
            "job_id": "j1",
            "lease_token": "l1",
            "meeting_type": meeting_type,
            "tracks": [{"track_id": "t1", "source": "mic"}],
            "pad_ms": 200,
            "merge_gap_ms": 1000,
            "max_cut_seconds": 29.5,
            "max_speaker_seconds": 600,
            "heartbeat_seconds": 30,
        }
    )


def test_cuts_turns_transcribes_with_speakers_and_cleans_up() -> None:
    engines, client = Engines(), FakeClient()
    assert indic_worker.run_job(job(), client, engines) == "done"  # type: ignore[arg-type]
    body = client.sent
    assert body is not None
    cuts = sorted(engines.asr.cuts)  # transcribed WORKER_PARALLEL at once: any order
    assert all(end - start <= 29_500 for start, end in cuts)  # padding included
    assert cuts[0][0] == 0  # padding never before the start
    segments = body["tracks"][0]["segments"]
    assert [s["speaker"] for s in segments] == [0, 0, 1, 0]  # the 40 s turn is split in two
    assert {sp["speaker"] for sp in body["tracks"][0]["speakers"]} == {0, 1}
    m = body["metrics"]
    assert m["audio_seconds"] == 50.0 and m["cuts"] == 4
    assert m["peak_memory_mb"] > 0 and m["threads"] >= 1 and "real_time_factor" in m
    assert body["embedding_model"] == "sherpa-onnx:fake-emb"
    assert all(not f.exists() for f in client.folders)  # the audio is gone


def test_the_online_mic_is_me_and_gets_no_embedding() -> None:
    engines, client = Engines(), FakeClient()
    indic_worker.run_job(job("online"), client, engines)  # type: ignore[arg-type]
    assert client.sent is not None and client.sent["tracks"][0]["speakers"] == []


def test_a_stop_from_the_app_abandons_the_job_and_deletes_the_audio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engines, client = Engines(), FakeClient()
    calls = {"n": 0}
    real = indic_worker.Heartbeat.check

    def stop_after_two(self: indic_worker.Heartbeat) -> None:
        calls["n"] += 1
        if calls["n"] > 3:
            self.stopped.set()
        real(self)

    monkeypatch.setattr(indic_worker.Heartbeat, "check", stop_after_two)
    assert indic_worker.run_job(job(), client, engines) == "stopped"  # type: ignore[arg-type]
    assert client.sent is None and client.failed is None
    assert len(engines.asr.cuts) <= 2  # stopped within a cut
    assert all(not f.exists() for f in client.folders)


def test_a_failure_is_reported_by_type_only() -> None:
    engines, client = Engines(), FakeClient()

    def broken(piece: Any, offset: int, depth: int) -> list[AsrSegment]:  # noqa: ANN401
        raise RuntimeError("model said: एईपीएस secret words")

    engines.asr._decode_piece = broken  # type: ignore[method-assign]
    assert indic_worker.run_job(job(), client, engines) == "failed"  # type: ignore[arg-type]
    assert client.failed == "RuntimeError"
    assert all(not f.exists() for f in client.folders)


def test_the_heartbeat_runs_apart_and_stops_when_the_app_says_so() -> None:
    """beat_loop renews the lease and sets `stopped` once the app answers continue:
    false (it runs in its own process, so busy models cannot starve it)."""
    import os
    import threading

    import httpx

    answers = iter([True, True, False])
    seen: list[str] = []

    def app(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        assert request.headers["Authorization"] == "Bearer tok"
        return httpx.Response(200, json={"continue": next(answers)})

    stopped, done = threading.Event(), threading.Event()
    indic_worker.beat_loop(
        "http://app", "tok", "j1", "l1", 0.01, stopped, done, os.getppid(),
        transport=httpx.MockTransport(app),
    )  # fmt: skip
    assert stopped.is_set() and len(seen) == 3
    assert seen[0] == "/api/worker/transcription/jobs/j1/heartbeat"


def test_evaluate_mode_claims_only_trial_jobs_and_runs_the_trial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`indic-worker --evaluate-enhancement` (10.21) used to crash: main() had no
    `evaluate` argument. It asks for trial jobs only and runs the trial on them."""
    from smriti_worker import indic_worker

    claimed: list[str | None] = []
    ran: list[str] = []

    class FakeClient:
        def __init__(self, settings: object) -> None: ...

        def claim(self, stage: str | None = None) -> object:
            claimed.append(stage)
            return types.SimpleNamespace(id="j1", data={"tracks": []})

    class FakeEngines:
        asr = types.SimpleNamespace(model_name="m")

        def __init__(self, settings: object) -> None: ...

        def load(self) -> None: ...

    monkeypatch.setattr(indic_worker, "Client", FakeClient)
    monkeypatch.setattr(indic_worker, "Engines", FakeEngines)
    monkeypatch.setattr(
        indic_worker, "evaluate_enhancement", lambda j, c, e: ran.append(j.id) or "done"
    )
    monkeypatch.setattr(indic_worker, "run_job", lambda *a: pytest.fail("not a trial job"))

    assert indic_worker.main(once=True, evaluate=True) == 0
    assert claimed == [indic_worker.EVAL_STAGE]
    assert ran == ["j1"]

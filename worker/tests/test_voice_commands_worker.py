"""The voice-command recognizer service (18.9): one command claimed, recognized and
answered; failures reported by type only; nothing when no command waits."""

import base64
import json

import httpx
import numpy as np

from smriti_worker.voice_commands import serve_one


def _client(handler) -> httpx.Client:  # noqa: ANN001
    transport = httpx.MockTransport(handler)
    return httpx.Client(base_url="https://app.example/smriti", transport=transport)


def test_one_command_is_recognized_and_answered() -> None:
    seen: list[tuple[str, dict]] = []
    pcm = (np.sin(np.arange(16000) / 5) * 3000).astype(np.int16)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        seen.append((request.url.path, body))
        if request.url.path.endswith("/claim"):
            audio = base64.b64encode(pcm.tobytes()).decode()
            return httpx.Response(200, json={"id": "c1", "sample_rate": 16000, "audio": audio})
        return httpx.Response(200, json={})

    got: list[int] = []

    def recognize(samples: np.ndarray) -> str:
        got.append(len(samples))
        return "smriti stop recording"

    assert serve_one(_client(handler), "test-model", recognize, 1.0) is True
    assert got == [16000]
    path, body = seen[-1]
    assert path == "/smriti/api/worker/voice-commands/c1/result"
    assert body["text"] == "smriti stop recording" and body["model"] == "test-model"
    assert body["recognize_ms"] >= 0


def test_no_command_waiting_and_a_failure_reported_by_type() -> None:
    assert serve_one(_client(lambda r: httpx.Response(204)), "m", lambda s: "", 0.1) is False

    posted: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/claim"):
            return httpx.Response(200, json={"id": "c2", "sample_rate": 16000, "audio": ""})
        posted.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={})

    def broken(samples: np.ndarray) -> str:
        raise RuntimeError("secret words must not leave")

    assert serve_one(_client(handler), "m", broken, 0.1) is True
    assert posted == [("/smriti/api/worker/voice-commands/c2/fail", {"error_type": "RuntimeError"})]

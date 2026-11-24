"""ASR_PROVIDER=sarvam against a mocked Sarvam batch API (no network): the job
flow (create, upload, start, poll, download), the API key only on api.sarvam.ai
and never on the presigned storage URLs, phrase-level timestamps mapped to
segments without words, the unmodified reply kept, and clear errors."""

import io
import json
from typing import Any

import httpx
import pytest

from smriti_backend.settings import Settings
from smriti_worker.asr import build_transcriber
from smriti_worker.sarvam import (
    SarvamConfigError,
    SarvamError,
    SarvamTranscriber,
    SarvamUnavailable,
    to_result,
)

KEY = "sk-test-not-a-real-key"
UPLOAD = "https://blob.example.net/in/audio.wav?sig=up"
DOWNLOAD = "https://blob.example.net/out/0.json?sig=down"
# Synthetic, in the documented shape (phrases, not words).
REPLY = {
    "request_id": "r1",
    "transcript": "नमस्ते everyone. Launch Friday ko hai.",
    "language_code": "hi-IN",
    "timestamps": {
        "words": ["नमस्ते everyone.", "Launch Friday ko hai."],
        "start_time_seconds": [0.01, 2.8],
        "end_time_seconds": [2.5, 5.25],
    },
}


def settings(**values: Any) -> Settings:  # noqa: ANN401
    base: dict[str, Any] = {
        "postgres_password": "x",
        "jwt_secret": "x" * 40,
        "environment": "development",
        "asr_provider": "sarvam",
        "sarvam_api_key": KEY,
        "sarvam_poll_seconds": 5,
        "sarvam_job_timeout_seconds": 60,
    }
    return Settings(**{**base, **values})  # type: ignore[arg-type]


class FakeSarvam:
    """The batch API as documented; `states` are the polled job states in order."""

    def __init__(
        self, states: list[str] | None = None, reply: dict[str, Any] | None = None
    ) -> None:
        self.states = states or ["Pending", "Running", "Completed"]
        self.reply = reply or REPLY
        self.requests: list[httpx.Request] = []
        self.overrides: dict[str, httpx.Response] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        for prefix, response in self.overrides.items():
            if path.endswith(prefix):
                return response
        if request.url.host == "blob.example.net":
            if request.method == "PUT":
                return httpx.Response(201)
            return httpx.Response(200, json=self.reply)
        if path == "/speech-to-text/job/v1":
            return httpx.Response(202, json={"job_id": "job_1", "job_state": "Accepted"})
        if path.endswith("/upload-files"):
            return httpx.Response(200, json={"upload_urls": {"audio.wav": {"file_url": UPLOAD}}})
        if path.endswith("/start"):
            return httpx.Response(200, json={"job_state": "Pending"})
        if path.endswith("/status"):
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            return httpx.Response(
                200,
                json={
                    "job_state": state,
                    "job_details": [
                        {
                            "inputs": [{"file_name": "audio.wav", "file_id": "0"}],
                            "outputs": [{"file_name": "0.json", "file_id": "0"}],
                            "state": "Success",
                        }
                    ],
                },
            )
        if path.endswith("/download-files"):
            return httpx.Response(200, json={"download_urls": {"0.json": {"file_url": DOWNLOAD}}})
        return httpx.Response(404, json={"error": "unexpected " + path})


def transcriber(
    fake: FakeSarvam,
    sleeps: list[float] | None = None,
    **values: Any,  # noqa: ANN401
) -> SarvamTranscriber:
    clock = iter(range(0, 10_000, 10))
    return SarvamTranscriber(
        settings(**values),
        transport=httpx.MockTransport(fake),
        sleep=(sleeps if sleeps is not None else []).append,
        clock=lambda: float(next(clock)),
    )


def audio() -> io.BytesIO:
    data = io.BytesIO(b"RIFF....WAVEfmt synthetic")
    data.name = "/data/storage/conversations/c/audio/mic-1.wav"
    return data


def test_batch_flow_and_result() -> None:
    fake, sleeps = FakeSarvam(), []
    result = transcriber(fake, sleeps).transcribe(audio())

    calls = [(r.method, r.url.host, r.url.path) for r in fake.requests]
    assert calls == [
        ("POST", "api.sarvam.ai", "/speech-to-text/job/v1"),
        ("POST", "api.sarvam.ai", "/speech-to-text/job/v1/upload-files"),
        ("PUT", "blob.example.net", "/in/audio.wav"),
        ("POST", "api.sarvam.ai", "/speech-to-text/job/v1/job_1/start"),
        ("GET", "api.sarvam.ai", "/speech-to-text/job/v1/job_1/status"),
        ("GET", "api.sarvam.ai", "/speech-to-text/job/v1/job_1/status"),
        ("GET", "api.sarvam.ai", "/speech-to-text/job/v1/job_1/status"),
        ("POST", "api.sarvam.ai", "/speech-to-text/job/v1/download-files"),
        ("GET", "blob.example.net", "/out/0.json"),
    ]
    assert sleeps == [5, 5]
    create = json.loads(fake.requests[0].content)
    assert create == {
        "job_parameters": {
            "model": "saaras:v4",
            "mode": "codemix",
            "language_code": "unknown",
            "with_timestamps": True,
            "with_diarization": False,
        }
    }
    assert json.loads(fake.requests[1].content) == {"job_id": "job_1", "files": ["audio.wav"]}
    # The key goes to Sarvam's API only, never to the storage URLs.
    for r in fake.requests:
        on_api = r.url.host == "api.sarvam.ai"
        assert (r.headers.get("api-subscription-key") == KEY) is on_api
    put = fake.requests[2]
    assert put.headers["x-ms-blob-type"] == "BlockBlob"
    assert put.headers["content-type"] == "audio/x-wav"
    assert put.content == b"RIFF....WAVEfmt synthetic"
    assert json.loads(fake.requests[7].content) == {"job_id": "job_1", "files": ["0.json"]}

    assert [(s.start_ms, s.end_ms, s.text) for s in result.segments] == [
        (10, 2500, "नमस्ते everyone."),
        (2800, 5250, "Launch Friday ko hai."),
    ]
    assert all(s.words == [] and s.avg_logprob is None for s in result.segments)
    assert result.language == "hi-IN" and result.duration_ms == 5250
    assert result.provider_output is not None
    assert result.provider_output["transcript"] == REPLY["transcript"]  # kept as returned


def test_chunks_key_and_missing_timestamps() -> None:
    chunks = {**REPLY, "timestamps": {**REPLY["timestamps"]}}
    chunks["timestamps"]["chunks"] = chunks["timestamps"].pop("words")
    assert len(to_result(chunks).segments) == 2
    bare = to_result({"transcript": "Sirf text", "language_code": "hi-IN"})
    assert [(s.start_ms, s.end_ms, s.text) for s in bare.segments] == [(0, 0, "Sirf text")]


JOB = "/speech-to-text/job/v1"
FAILED = {"job_state": "Failed", "error_message": "bad audio"}
FILE_FAILED = {
    "job_state": "Completed",
    "job_details": [{"state": "API Error", "error_message": "too long"}],
}


@pytest.mark.parametrize(
    ("path", "response", "error", "words"),
    [
        (JOB, httpx.Response(403, json={"error": "invalid key"}), SarvamConfigError, "API key"),
        (JOB, httpx.Response(503, text="busy"), SarvamUnavailable, "SARVAM_FALLBACK_AFTER"),
        ("/upload-files", httpx.Response(429, text="slow down"), SarvamUnavailable, "rate-limit"),
        ("/status", httpx.Response(200, json=FAILED), SarvamConfigError, "bad audio"),
        ("/status", httpx.Response(200, json=FILE_FAILED), SarvamConfigError, "too long"),
    ],
)
def test_failures_are_clear(path: str, response: httpx.Response, error: type, words: str) -> None:
    fake = FakeSarvam()
    fake.overrides[path] = response
    with pytest.raises(error, match=words):
        transcriber(fake).transcribe(audio())


def test_a_job_that_never_finishes_times_out() -> None:
    with pytest.raises(SarvamError, match="SARVAM_JOB_TIMEOUT_SECONDS"):
        transcriber(FakeSarvam(states=["Running"]), sarvam_job_timeout_seconds=30).transcribe(
            audio()
        )


def test_needs_a_key_and_development() -> None:
    with pytest.raises(SarvamConfigError, match="SARVAM_API_KEY"):
        build_transcriber(settings(sarvam_api_key=""))
    with pytest.raises(ValueError, match="ENVIRONMENT=development"):
        settings(environment="pilot")
    t = build_transcriber(settings())
    assert t.model_name == "sarvam:saaras:v4:codemix"
    assert getattr(t, "is_cloud", False) and getattr(t, "provider", None) == "sarvam"
    local = build_transcriber(settings(asr_provider="faster_whisper", environment="production"))
    assert getattr(local, "provider", None) == "faster_whisper"


def test_the_app_shows_the_sarvam_badge() -> None:
    from smriti_backend.cloud import active_cloud_providers

    assert active_cloud_providers(settings()) == ["sarvam"]
    assert active_cloud_providers(settings(asr_provider="faster_whisper")) == []

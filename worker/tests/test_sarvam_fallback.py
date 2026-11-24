"""Plan 4.11, the Sarvam side, against a mocked API (no network): which failures
make Sarvam "unavailable" (so the next provider takes over) and which do not.

- credits: 402 insufficient_quota_error and 429 seat_budget_exhausted_error,
  immediately, no retry (Sarvam's docs: do not retry 402);
- rate limits: 429 rate_limit_exceeded_error / model_rate_limit_exceeded_error
  retried with backoff (1 s doubling) SARVAM_RATE_LIMIT_RETRIES times, then unavailable;
- outages: 500/502/503 and network errors retried until they have lasted
  SARVAM_FALLBACK_AFTER_SECONDS, then unavailable; a job stuck past
  SARVAM_JOB_TIMEOUT_SECONDS too;
- a rejected key (403 invalid_api_key_error) is SarvamAuthError: never unavailable."""

import httpx
import pytest

from smriti_worker.asr import ProviderUnavailable
from smriti_worker.sarvam import SarvamAuthError, SarvamTranscriber

from .test_sarvam import JOB, FakeSarvam, audio, settings


def err(status: int, code: str, message: str = "x") -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": message, "code": code}})


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def __call__(self) -> float:
        return self.now


class Flaky(FakeSarvam):
    """Answers the first `failures` calls to `path` with `response`, then normally."""

    def __init__(self, path: str, response: httpx.Response | Exception, failures: int) -> None:
        super().__init__()
        self.path, self.response, self.failures = path, response, failures
        self.hits = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(self.path) and self.hits < self.failures:
            self.hits += 1
            self.requests.append(request)
            if isinstance(self.response, Exception):
                raise self.response
            return self.response
        return super().__call__(request)


def run(fake: FakeSarvam, **values: object) -> tuple[object, Clock]:
    clock = Clock()
    t = SarvamTranscriber(
        settings(**values), transport=httpx.MockTransport(fake), sleep=clock.sleep, clock=clock
    )
    return t.transcribe(audio()), clock


@pytest.mark.parametrize(
    "response",
    [
        err(402, "insufficient_quota_error", "No credits available."),
        err(429, "seat_budget_exhausted_error", "Seat budget used up"),
    ],
)
def test_no_credits_is_unavailable_at_once(response: httpx.Response) -> None:
    fake = Flaky(JOB, response, failures=99)
    with pytest.raises(ProviderUnavailable) as caught:
        run(fake)
    assert caught.value.reason == "credits_exhausted"
    assert fake.hits == 1  # never retried


def test_a_rate_limit_that_clears_is_retried_with_backoff() -> None:
    fake = Flaky(JOB, err(429, "rate_limit_exceeded_error", "Rate limit exceeded"), failures=3)
    result, clock = run(fake)
    assert result.segments  # transcribed by Sarvam after all
    assert clock.sleeps[:3] == [1.0, 2.0, 4.0]


def test_a_rate_limit_that_persists_is_unavailable() -> None:
    fake = Flaky(JOB, err(429, "model_rate_limit_exceeded_error"), failures=99)
    with pytest.raises(ProviderUnavailable) as caught:
        run(fake, sarvam_rate_limit_retries=4)
    assert caught.value.reason == "rate_limited"
    assert fake.hits == 5  # the first try + 4 retries


@pytest.mark.parametrize(
    "response",
    [
        err(500, "internal_server_error"),
        err(502, "model_call_failed"),
        err(503, "model_overloaded"),
        httpx.ConnectError("connection refused"),
    ],
)
def test_a_short_outage_is_ridden_out(response: object) -> None:
    fake = Flaky("/upload-files", response, failures=4)  # type: ignore[arg-type]
    result, clock = run(fake, sarvam_fallback_after_seconds=600)
    assert result.segments and sum(clock.sleeps[:4]) == 15.0  # 1 + 2 + 4 + 8 s


def test_an_outage_longer_than_the_window_is_unavailable() -> None:
    fake = Flaky(JOB, err(503, "model_overloaded"), failures=10_000)
    with pytest.raises(ProviderUnavailable) as caught:
        run(fake, sarvam_fallback_after_seconds=120)
    assert caught.value.reason == "outage"
    assert "SARVAM_FALLBACK_AFTER_SECONDS" in str(caught.value)


def test_a_stuck_job_is_an_outage() -> None:
    with pytest.raises(ProviderUnavailable) as caught:
        run(FakeSarvam(states=["Running"]), sarvam_job_timeout_seconds=30)
    assert caught.value.reason == "outage"


def test_a_rejected_key_never_counts_as_unavailable() -> None:
    fake = Flaky(JOB, err(403, "invalid_api_key_error", "Invalid API key"), failures=99)
    with pytest.raises(SarvamAuthError) as caught:
        run(fake)
    assert not isinstance(caught.value, ProviderUnavailable)
    assert fake.hits == 1


def test_billed_seconds_come_from_the_audio() -> None:
    result, _ = run(FakeSarvam())
    # The synthetic upload is not decodable audio: Sarvam's last timestamp is used.
    assert result.billed_seconds == 5.25  # type: ignore[attr-defined]

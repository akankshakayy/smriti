"""ASR_PROVIDER=sarvam: Sarvam's Saaras speech-to-text through its batch API.

A **cloud** service, so development only and only for CLOUD_ALLOWED_RECORDINGS
(CLAUDE.md rule 1): the transcribe stage checks that before any audio is sent,
and the settings refuse sarvam outside ENVIRONMENT=development. The real-time
REST endpoint takes at most 30 s of audio; meetings are longer, so the batch
API (up to 2 hours per file) is used, one job per track:

    POST /speech-to-text/job/v1                 {"job_parameters": {...}} -> job_id
    POST /speech-to-text/job/v1/upload-files    {"job_id", "files": [name]} -> presigned URL
    PUT  <presigned URL>                        the audio (x-ms-blob-type: BlockBlob)
    POST /speech-to-text/job/v1/{job_id}/start
    GET  /speech-to-text/job/v1/{job_id}/status until Completed / Failed
    POST /speech-to-text/job/v1/download-files  {"job_id", "files": [output]} -> URL
    GET  <presigned URL>                        the result JSON

Every call to api.sarvam.ai carries the `api-subscription-key` header
(SARVAM_API_KEY); the presigned storage URLs never get it.

What Sarvam returns (docs, 2026-11; checked again by the eval): the transcript
plus **phrase-level** timestamps (`timestamps.words`, called `chunks` in some
examples: parallel lists of phrases, start and end seconds). **No word-level
timestamps and no confidence scores.** So segments here have no words: the
diarize stage labels each phrase as a whole, and no low-confidence highlights
are shown. The full reply is kept unmodified in the raw output (rule 2).
"""

import io
import logging
import mimetypes
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO

import httpx

from smriti_backend.settings import Settings
from smriti_worker.asr import AsrResult, AsrSegment, ProviderUnavailable, UnreadableAudioError

logger = logging.getLogger(__name__)

JOB_PATH = "speech-to-text/job/v1"
DONE_STATES = {"Completed", "PartiallyCompleted"}
FAILED_STATES = {"Failed"}


# Sarvam's documented error codes (docs.sarvam.ai, "Errors & troubleshooting"):
# {"error": {"message": ..., "code": ...}}. Credits: 402 insufficient_quota_error
# ("No credits available.", per organisation, do not retry); a seat's spend budget:
# 429 seat_budget_exhausted_error. Rate limits: 429 rate_limit_exceeded_error (also
# 503), model_rate_limit_exceeded_error, audio_duration_busy_error. Outages: 500
# internal_server_error, 502 model_call_failed, 503 model_overloaded. Key: 403
# invalid_api_key_error (Sarvam uses 403, not 401).
CREDIT_CODES = {"insufficient_quota_error", "seat_budget_exhausted_error"}
RATE_LIMIT_CODES = {
    "rate_limit_exceeded_error",
    "model_rate_limit_exceeded_error",
    "audio_duration_busy_error",
}
MAX_BACKOFF_SECONDS = 60.0


class SarvamError(Exception):
    """A Sarvam call failed in a way a later retry may fix."""


class SarvamConfigError(Exception):
    """Retrying will not help: a rejected request, a failed file, no key."""


class SarvamAuthError(SarvamConfigError):
    """Sarvam rejected the API key (403 invalid_api_key_error). Never falls back
    silently: the job fails and admins are told (plan 4.11)."""


class SarvamUnavailable(ProviderUnavailable, SarvamError):
    """Credits exhausted, rate limits that outlasted the retries, or an outage longer
    than SARVAM_FALLBACK_AFTER_SECONDS: the next provider may take over."""


def error_code(response: httpx.Response) -> str | None:
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        return None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) else None


def _ms(seconds: object) -> int | None:
    return round(float(seconds) * 1000) if isinstance(seconds, int | float) else None


def audio_seconds(data: bytes) -> float | None:
    """The audio's length, by demuxing (browser WebM files often carry no duration
    in their header). None if it cannot be read."""
    import av

    try:
        with av.open(io.BytesIO(data)) as container:
            if container.duration:
                return container.duration / 1_000_000
            stream = container.streams.audio[0]
            end = 0.0
            for packet in container.demux(stream):
                if packet.pts is not None and packet.time_base is not None:
                    end = max(end, float((packet.pts + (packet.duration or 0)) * packet.time_base))
            return end or None
    except Exception:  # unreadable here: Sarvam's own timestamps are used instead
        return None


def to_result(reply: dict[str, Any], billed_seconds: float | None = None) -> AsrResult:
    """Our record of one Sarvam result JSON (phrase-level timestamps, no words)."""
    transcript = str(reply.get("transcript") or "").strip()
    language = reply.get("language_code") if isinstance(reply.get("language_code"), str) else None
    stamps = reply.get("timestamps") if isinstance(reply.get("timestamps"), dict) else {}
    phrases = stamps.get("words") or stamps.get("chunks") or []
    starts = stamps.get("start_time_seconds") or []
    ends = stamps.get("end_time_seconds") or []
    segments: list[AsrSegment] = []
    if isinstance(phrases, list) and len(phrases) == len(starts) == len(ends):
        for text, start, end in zip(phrases, starts, ends, strict=True):
            start_ms, end_ms = _ms(start), _ms(end)
            if not isinstance(text, str) or not text.strip() or start_ms is None or end_ms is None:
                continue
            segments.append(
                AsrSegment(start_ms, max(end_ms, start_ms), text.strip(), language, None, None)
            )
    if not segments and transcript:
        # No usable timestamps: one segment, timed 0..unknown (diarization cannot
        # place it well; the eval flags it as missed speech).
        logger.warning("Sarvam reply had no usable timestamps; keeping the text as one segment")
        segments = [AsrSegment(0, 0, transcript, language, None, None)]
    return AsrResult(
        language=language,
        language_probability=None,
        duration_ms=max((s.end_ms for s in segments), default=0),
        segments=segments,
        provider_output=reply,
        billed_seconds=billed_seconds
        if billed_seconds is not None
        else max((s.end_ms for s in segments), default=0) / 1000,
    )


class SarvamTranscriber:
    provider = "sarvam"
    is_cloud = True

    def __init__(
        self,
        settings: Settings,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if settings.sarvam_api_key is None:
            raise SarvamConfigError("ASR_PROVIDER=sarvam needs SARVAM_API_KEY (in .env)")
        self._settings = settings
        self._sleep, self._clock = sleep, clock
        timeout = settings.sarvam_http_timeout_seconds
        self._api = httpx.Client(
            base_url=settings.sarvam_base_url.rstrip("/") + "/",
            headers={"api-subscription-key": settings.sarvam_api_key.get_secret_value()},
            timeout=timeout,
            transport=transport,
        )
        # Presigned storage URLs: no API key.
        self._blob = httpx.Client(timeout=timeout, transport=transport, follow_redirects=True)

    @property
    def model_name(self) -> str:
        return f"sarvam:{self._settings.sarvam_model}:{self._settings.sarvam_mode}"

    def transcribe(self, audio: BinaryIO) -> AsrResult:
        name = "audio" + (Path(str(getattr(audio, "name", ""))).suffix or ".wav")
        data = audio.read()
        seconds = audio_seconds(data)
        s = self._settings
        job = self._post(
            JOB_PATH,
            {
                "job_parameters": {
                    "model": s.sarvam_model,
                    "mode": s.sarvam_mode,
                    "language_code": s.sarvam_language_code,
                    "with_timestamps": True,
                    # Smriti diarizes on premises; Sarvam's is beta and not used.
                    "with_diarization": False,
                }
            },
        )
        job_id = _field(job, "job_id")
        upload = self._post(f"{JOB_PATH}/upload-files", {"job_id": job_id, "files": [name]})
        url = _presigned(upload, "upload_urls", name)
        self._put(url, data, name)
        self._post(f"{JOB_PATH}/{job_id}/start", None)
        status = self._wait(job_id)
        output = _output_name(status)
        download = self._post(f"{JOB_PATH}/download-files", {"job_id": job_id, "files": [output]})
        reply = self._get_json(_presigned(download, "download_urls", output))
        reply.setdefault("job_id", job_id)
        return to_result(reply, seconds)

    # --- HTTP -------------------------------------------------------------------

    def _classify(self, response: httpx.Response, what: str) -> str | None:
        """None when it worked; "rate_limit" / "outage" when worth retrying; raises
        for everything a retry cannot fix."""
        status = response.status_code
        if status < 400:
            return None
        code, body = error_code(response), response.text[:300]
        if status == 402 or code in CREDIT_CODES:
            raise SarvamUnavailable(
                "credits_exhausted", f"Sarvam has no credits left ({status} {code}): {body}"
            )
        if status in (401, 403):
            raise SarvamAuthError(f"Sarvam rejected the API key ({status} {code}) on {what}")
        if status == 429 or code in RATE_LIMIT_CODES:
            return "rate_limit"
        if status >= 500:
            return "outage"
        if status in (400, 422) and "audio" in body.lower():
            raise UnreadableAudioError(f"Sarvam could not read the audio: {body}")
        raise SarvamConfigError(f"Sarvam rejected {what} ({status} {code}): {body}")

    def _send(self, what: str, call: Callable[[], httpx.Response]) -> httpx.Response:
        """One request, retried in place: rate limits up to SARVAM_RATE_LIMIT_RETRIES
        times, outages (5xx, network) until SARVAM_FALLBACK_AFTER_SECONDS, with
        exponential backoff (1 s doubling, 60 s cap). Then SarvamUnavailable."""
        s = self._settings
        rate_limited, outage_since, delay = 0, None, 1.0
        while True:
            try:
                response = call()
                problem, detail = self._classify(response, what), response.text[:200]
            except httpx.HTTPError as exc:
                problem, detail = "outage", f"unreachable: {type(exc).__name__}: {exc}"
            if problem is None:
                return response
            if problem == "rate_limit":
                rate_limited += 1
                if rate_limited > s.sarvam_rate_limit_retries:
                    raise SarvamUnavailable(
                        "rate_limited",
                        f"Sarvam kept rate-limiting {what} after {s.sarvam_rate_limit_retries} "
                        f"retries: {detail}",
                    )
            else:
                now = self._clock()
                outage_since = now if outage_since is None else outage_since
                if now - outage_since >= s.sarvam_fallback_after_seconds:
                    raise SarvamUnavailable(
                        "outage",
                        f"Sarvam unavailable for {now - outage_since:.0f} s on {what} "
                        f"(SARVAM_FALLBACK_AFTER_SECONDS): {detail}",
                    )
            logger.warning("Sarvam %s: %s; retrying in %.0f s", what, problem, delay)
            self._sleep(delay)
            delay = min(delay * 2, MAX_BACKOFF_SECONDS)

    def _post(self, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        response = self._send(
            path, lambda: self._api.post(path, json=body) if body else self._api.post(path)
        )
        return _json(response, path)

    def _put(self, url: str, data: bytes, name: str) -> None:
        content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
        self._send(
            "the audio upload",
            lambda: self._blob.put(
                url,
                content=data,
                headers={"x-ms-blob-type": "BlockBlob", "Content-Type": content_type},
            ),
        )

    def _get_json(self, url: str) -> dict[str, Any]:
        return _json(self._send("the result download", lambda: self._blob.get(url)), "the result")

    def _wait(self, job_id: str) -> dict[str, Any]:
        deadline = self._clock() + self._settings.sarvam_job_timeout_seconds
        while True:
            response = self._send(
                "job status", lambda: self._api.get(f"{JOB_PATH}/{job_id}/status")
            )
            status = _json(response, "job status")
            state = status.get("job_state")
            if state in DONE_STATES:
                return status
            if state in FAILED_STATES:
                reason = status.get("error_message") or _file_errors(status)
                raise SarvamConfigError(f"Sarvam job {job_id} failed: {reason}")
            if self._clock() >= deadline:
                limit = self._settings.sarvam_job_timeout_seconds
                raise SarvamUnavailable(
                    "outage",
                    f"Sarvam job {job_id} still {state} after {limit:.0f} s "
                    "(SARVAM_JOB_TIMEOUT_SECONDS)",
                )
            self._sleep(self._settings.sarvam_poll_seconds)


def _json(response: httpx.Response, what: str) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError as exc:
        raise SarvamError(f"Sarvam {what}: not JSON: {response.text[:300]}") from exc
    if not isinstance(data, dict):
        raise SarvamError(f"Sarvam {what}: unexpected reply: {response.text[:300]}")
    return data


def _field(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise SarvamError(f"Sarvam reply has no {key}: {str(data)[:300]}")
    return value


def _presigned(data: dict[str, Any], key: str, name: str) -> str:
    urls = data.get(key)
    entry = urls.get(name) if isinstance(urls, dict) else None
    url = entry.get("file_url") if isinstance(entry, dict) else None
    if not isinstance(url, str) or not url.startswith("https://"):
        raise SarvamError(f"Sarvam gave no {key} for {name}")
    return url


def _file_errors(status: dict[str, Any]) -> str:
    details = status.get("job_details") if isinstance(status.get("job_details"), list) else []
    return (
        "; ".join(
            f"{d.get('state')}: {d.get('error_message')}" for d in details if isinstance(d, dict)
        )
        or "no reason given"
    )


def _output_name(status: dict[str, Any]) -> str:
    """The result file of our one input file (fails if Sarvam could not process it)."""
    details = status.get("job_details") if isinstance(status.get("job_details"), list) else []
    for detail in details:
        if not isinstance(detail, dict):
            continue
        if detail.get("state") not in (None, "Success"):
            raise SarvamConfigError(
                f"Sarvam could not transcribe the track: {_file_errors(status)}"
            )
        outputs = detail.get("outputs") if isinstance(detail.get("outputs"), list) else []
        for output in outputs:
            if isinstance(output, dict) and isinstance(output.get("file_name"), str):
                return str(output["file_name"])
    raise SarvamError(f"Sarvam finished without an output file: {_file_errors(status)}")

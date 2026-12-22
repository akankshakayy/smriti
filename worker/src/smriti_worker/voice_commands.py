"""The voice-command recognizer on the R730 host (plan 18.9):
`python -m smriti_worker voice-commands`, user service `smriti-voice-commands`.

It keeps one model loaded (VOICE_COMMAND_MODEL, chosen by measurement in 18.8:
`indic_core` = Indic-Transcribe core, or `faster_whisper:<size>`) and holds a long
request open to the app (`/worker/voice-commands/claim`, the Indic worker's service
token). A person's few seconds of command audio arrive in that reply, are recognized in
memory and the text is posted back. Nothing is written to disk and no text is logged:
log lines hold numbers only.
"""

from __future__ import annotations

import base64
import logging
import time
from collections.abc import Callable
from typing import Any

import httpx

from smriti_backend.settings import Settings, get_settings

logger = logging.getLogger(__name__)
API = "/api/worker/voice-commands"


def load_recognizer(settings: Settings) -> tuple[str, Callable[[Any], str]]:
    """(model name, int16 samples -> text), loaded once."""
    name = settings.voice_command_model
    threads = settings.voice_command_threads
    if name == "indic_core":
        import torch

        from smriti_worker.candidates.indic import IndicTranscribeTranscriber
        from smriti_worker.loudness import normalize

        torch.set_num_threads(threads)
        asr = IndicTranscribeTranscriber(settings, "core")
        asr.load()

        def indic(pcm: Any) -> str:  # noqa: ANN401
            if settings.indic_worker_loudness_target_dbfs is not None:
                pcm = normalize(
                    pcm,
                    settings.indic_worker_loudness_target_dbfs,
                    settings.indic_worker_max_gain_db,
                )
            return " ".join(s.text for s in asr._decode_piece(pcm, 0, 0)).strip()

        return asr.model_name, indic
    if name.startswith("faster_whisper:"):
        from faster_whisper import WhisperModel

        size = name.split(":", 1)[1]
        model = WhisperModel(
            size,
            device="cpu",
            compute_type="int8",
            cpu_threads=threads,
            download_root=str(settings.asr_model_dir),
        )

        def whisper(pcm: Any) -> str:  # noqa: ANN401
            segments, _ = model.transcribe(
                pcm.astype("float32") / 32768.0,
                beam_size=1,
                vad_filter=False,
                condition_on_previous_text=False,
                # A command is a few words: one pass, no temperature retries (which
                # loop on short Hindi clips), no timestamps.
                temperature=0.0,
                without_timestamps=True,
                max_new_tokens=64,
            )
            return " ".join(s.text for s in segments).strip()

        return f"faster-whisper {size}", whisper
    raise SystemExit(f"unknown VOICE_COMMAND_MODEL {name!r}")


def serve_one(http: httpx.Client, model: str, recognize: Callable[[Any], str], wait: float) -> bool:
    """Wait for one command, recognize it, post the text. False when none came."""
    import numpy as np

    r = http.post(f"{API}/claim", params={"wait": wait})
    if r.status_code == 204:
        return False
    r.raise_for_status()
    got = r.json()
    pcm = np.frombuffer(base64.b64decode(got["audio"]), dtype=np.int16)
    del got["audio"]
    started = time.monotonic()
    try:
        text = recognize(pcm)
    except Exception as exc:  # noqa: BLE001 - reported to the app (type only), loop goes on
        logger.exception("voice command failed")
        http.post(f"{API}/{got['id']}/fail", json={"error_type": type(exc).__name__})
        return True
    finally:
        seconds = len(pcm) / 16000
        del pcm
    ms = int((time.monotonic() - started) * 1000)
    http.post(f"{API}/{got['id']}/result", json={"text": text, "recognize_ms": ms, "model": model})
    logger.info("voice command: %.1f s of audio recognized in %d ms", seconds, ms)
    return True


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    settings = get_settings()
    if settings.indic_worker_token is None:
        raise SystemExit("INDIC_WORKER_TOKEN is not set")
    model, recognize = load_recognizer(settings)
    wait = settings.voice_command_claim_wait_seconds
    http = httpx.Client(
        base_url=settings.indic_worker_app_url.rstrip("/"),
        headers={"Authorization": f"Bearer {settings.indic_worker_token.get_secret_value()}"},
        timeout=httpx.Timeout(30.0, read=wait + 30),
    )
    logger.info(
        "voice-command recognizer ready (%s, %d threads)", model, settings.voice_command_threads
    )
    while True:
        try:
            serve_one(http, model, recognize, wait)
        except httpx.HTTPError as exc:
            logger.warning("voice commands: %s; retrying", type(exc).__name__)
            time.sleep(5)

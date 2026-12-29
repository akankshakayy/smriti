"""A new speaker version made exactly as live meetings are separated today (plan 10.72),
on the R730 host in the Indic worker's environment:

    python -m smriti_worker separation-host          # until no job is waiting
    python -m smriti_worker separation-host --once

It claims `separate_live` jobs with the Indic worker's service token, fetches the
recording while holding the lease, feeds it to `indic_live.process_window` window by
window as a live meeting would arrive, without transcribing, and clusters the pieces
with `live.assemble`. Only times and speaker numbers go back. So a past meeting shows
what the current live setup makes of it, scored on its answer key.
"""

import contextlib
import logging
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from smriti_backend.settings import get_settings
from smriti_worker.asr import SAMPLE_RATE
from smriti_worker.windowed import build_diarizer, engines, separate

logger = logging.getLogger(__name__)
STAGE = "separate_live"
BATCH_STAGE = "separate_batch"  # as uploads and Re-identify are separated (10.73)
MODELS = {STAGE: "smriti/live-cam++", BATCH_STAGE: "smriti/batch"}


def run_job(job: Any, client: Any, eng: Any, stage: str = STAGE) -> str:  # noqa: ANN401
    from smriti_worker.candidates.base import decode_pcm
    from smriti_worker.indic_worker import Heartbeat, Stopped

    beat = Heartbeat(client, job, max(5.0, float(job.data.get("heartbeat_seconds", 30)) / 2))
    beat.start()
    folder = Path(tempfile.mkdtemp(prefix="smriti-separation-"))
    started, audio_seconds = time.monotonic(), 0.0
    target = job.data.get("num_speakers_hint")
    turns: dict[str, list[list[int]]] = {}
    try:
        for t in job.data["tracks"]:
            if job.data["meeting_type"] == "online" and t["source"] == "mic":
                continue  # the person recording ("Me")
            path = folder / "track.audio"
            client.download(job, str(t["track_id"]), path)
            with path.open("rb") as f:
                pcm = decode_pcm(f)
            if stage == BATCH_STAGE:
                with path.open("rb") as f:
                    found = eng.whole.diarize(f, target)
                turns[t["source"]] = [[x.start_ms, x.end_ms, x.speaker] for x in found]
            path.unlink()
            audio_seconds += len(pcm) / SAMPLE_RATE
            if stage == STAGE:
                turns[t["source"]] = separate(eng, pcm, t["source"], job.data, target, beat.check)
        wall = time.monotonic() - started
        client.diarization(
            job,
            MODELS[stage],
            turns,
            {
                "audio_seconds": round(audio_seconds, 1),
                "wall_seconds": round(wall, 1),
                "rtf": round(wall / audio_seconds, 4) if audio_seconds else 0,
                "target": target or 0,
            },
        )
        logger.info(
            "job %s: %d voice(s), %.0f s audio, %.0f s work",
            job.id, len({(k, x[2]) for k, v in turns.items() for x in v}), audio_seconds, wall,
        )  # fmt: skip
        return "done"
    except Stopped:
        return "stopped"
    except Exception as exc:  # noqa: BLE001 - reported to the app by type only
        logger.exception("job %s failed", job.id)
        with contextlib.suppress(httpx.HTTPError):
            client.fail(job, type(exc).__name__, retryable=False)
        return "failed"
    finally:
        beat.end()
        shutil.rmtree(folder, ignore_errors=True)


def main(once: bool = False, wait_minutes: float = 0) -> int:
    from smriti_worker.indic_worker import Client

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    client = Client(settings)
    eng = engines(settings)
    eng.whole = build_diarizer(settings)  # as uploads and Re-identify
    until = time.monotonic() + wait_minutes * 60
    while True:
        for stage in (STAGE, BATCH_STAGE):
            if (job := client.claim(stage)) is not None:
                logger.info("job %s: %s", job.id, run_job(job, client, eng, stage))
                break
        else:
            if time.monotonic() >= until:
                return 0
            time.sleep(20)
            continue
        if once:
            return 0

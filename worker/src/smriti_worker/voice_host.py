"""The voice-model runner on the R730 host (plan 10.60): `python -m smriti_worker
voice-host`.

Claims `voice_embed` jobs with its own service token (scope `voice`,
VOICE_HOST_TOKEN), fetches the tracks the job names while holding the lease, decodes
each once into a temporary folder, then runs every model in its OWN child process
(one model in memory at a time; the child's peak resident memory is that model's
peak, reported per model). Each child renders the job's clips from the decoded audio
(memory-mapped), embeds them (with and without WPE dereverberation where asked) and
the public cohort, and the parent posts one part per model and preprocessing. The
batch diarizer's speaker-count sweep (voice_eval) runs in a child of its own.

Nothing of a meeting is kept on the host: the audio and the vectors live in a
temporary folder only while the job runs. The progress log (`--progress`) holds
numbers only: counts, seconds, megabytes.
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import multiprocessing
import os
import resource
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from smriti_backend.settings import Settings, get_settings
from smriti_worker import voice_clips

logger = logging.getLogger(__name__)

API = "/api/worker/voice"


class Progress:
    def __init__(self, path: str | None) -> None:
        self.path = Path(os.path.expanduser(path)) if path else None
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def __call__(self, event: str, **data: object) -> None:
        line = f"{datetime.now(UTC).isoformat(timespec='seconds')} VOICE HOST {event} " + (
            json.dumps(data, sort_keys=True, default=str)
        )
        logger.info(line)
        if self.path:
            with self.path.open("a") as f:
                f.write(line + "\n")


class Client:
    def __init__(self, base_url: str, token: str, transport: httpx.BaseTransport | None = None,
                 api: str = API) -> None:  # fmt: skip
        self.api = api
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(60.0, read=600.0),
            transport=transport,
        )

    def claim(self) -> dict[str, Any] | None:
        r = self._http.post(f"{self.api}/claim")
        if r.status_code == 204:
            return None
        r.raise_for_status()
        return dict(r.json())

    def download(self, job: dict[str, Any], track_id: str, to: Path) -> None:
        with self._http.stream(
            "GET",
            f"{self.api}/jobs/{job['job_id']}/tracks/{track_id}",
            headers={"X-Lease-Token": job["lease_token"]},
        ) as r:
            r.raise_for_status()
            with to.open("wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)

    def heartbeat(self, job: dict[str, Any]) -> bool:
        r = self._http.post(
            f"{self.api}/jobs/{job['job_id']}/heartbeat", json={"lease_token": job["lease_token"]}
        )
        r.raise_for_status()
        return bool(r.json().get("continue"))

    def post(self, job: dict[str, Any], what: str, body: dict[str, Any]) -> None:
        r = self._http.post(
            f"{self.api}/jobs/{job['job_id']}/{what}",
            json={"lease_token": job["lease_token"], **body},
        )
        r.raise_for_status()


# --- one model, in a child process ------------------------------------------------------------


def peak_mb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)


def _tracks(folder: Path, n: int) -> list[np.ndarray]:
    return [np.load(folder / f"{i}.npy", mmap_mode="r") for i in range(n)]


def model_parts(
    model: dict[str, Any],
    work: dict[str, Any],
    tracks: list[np.ndarray],
    e: Any,  # noqa: ANN401 - voice_eval.Embedder (embed, seconds_in, seconds_spent)
    cohort: np.ndarray,
) -> list[dict[str, Any]]:
    """One part per preprocessing: the clips' vectors (float32, base64), the public
    cohort, numbers per clip, CPU speed."""
    clips = [c for g in model.get("groups", []) for c in work["groups"].get(g, [])]
    out = []
    for pre in model.get("pres") or ["none"]:
        e.seconds_in = e.seconds_spent = 0.0
        if pre == "wpe":
            from smriti_worker.dereverb import dereverberate

            def embed(pcm: np.ndarray, e: Any = e) -> np.ndarray | None:  # noqa: ANN401
                return e.embed(dereverberate(np.asarray(pcm)))
        else:
            embed = e.embed
        keys, vectors, features = voice_clips.embed_group(clips, tracks, embed, work)
        raw, dim = voice_clips.pack(vectors)
        has_cohort = len(cohort) and cohort.shape[1] > 1
        craw, cdim = voice_clips.pack(list(cohort)) if has_cohort else (b"", 0)
        out.append(
            {
                "pre": pre,
                "keys": keys,
                "dim": dim or cdim,
                "vectors": base64.b64encode(raw).decode(),
                "cohort_rows": len(cohort) if craw else 0,
                "cohort": base64.b64encode(craw).decode(),
                "features": features,
                "audio_seconds": round(e.seconds_in, 1),
                "rtf": round(e.seconds_spent / e.seconds_in, 4) if e.seconds_in else None,
            }
        )
    return out


def model_child(model: dict[str, Any], work: dict[str, Any], folder: str, n_tracks: int,
                out: str, threads: int) -> None:  # fmt: skip
    """Load ONE model, embed the job's clips (each preprocessing asked) and the public
    cohort, write the result to `out`. Runs in a fresh process: its peak memory is the
    model's."""
    from smriti_worker.voice_eval import Embedder, model_path, public_cohort

    settings = get_settings()
    result: dict[str, Any] = {"model": model["name"], "parts": []}
    try:
        started = time.perf_counter()
        path = model_path(model["name"], settings)
        e = Embedder(path, threads)
        result["metrics"] = {
            "load_seconds": round(time.perf_counter() - started, 2),
            "size_mb": round(path.stat().st_size / 1e6, 1),
            "threads": threads,
        }
        cohort = public_cohort(settings, e) if work.get("cohort") else np.zeros((0, 1))
        tracks = _tracks(Path(folder), n_tracks)
        result["parts"] = model_parts(model, work, tracks, e, cohort)
        result["metrics"]["peak_mb"] = peak_mb()
    except Exception as exc:  # noqa: BLE001 - reported (type only), never stops the job
        result["error"] = type(exc).__name__
        result.setdefault("metrics", {})["peak_mb"] = peak_mb()
    Path(out).write_text(json.dumps(result))


def sweep_child(work: dict[str, Any], folder: str, n_tracks: int, out: str,
                threads: int) -> None:  # fmt: skip
    """voice_eval's batch speaker-count sweep: the sherpa-onnx diarizer on each named
    track at each threshold (turns: times and cluster numbers only)."""
    import io
    import wave

    from smriti_worker.diarization import SherpaOnnxDiarizer

    settings = get_settings()
    result: dict[str, Any] = {"model": "sweep", "turns": {}}
    try:
        tracks = _tracks(Path(folder), n_tracks)
        started = time.perf_counter()
        for sweep in work.get("sweeps", []):
            pcm = np.asarray(tracks[int(sweep["track"])], dtype=np.int16)
            buf = io.BytesIO()
            with wave.open(buf, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(voice_clips.SAMPLE_RATE)
                w.writeframes(pcm.tobytes())
            for th in sweep["thresholds"]:
                s = settings.model_copy(update={"diarization_cluster_threshold": float(th),
                                                "diarization_num_threads": threads})  # fmt: skip
                buf.seek(0)
                turns = SherpaOnnxDiarizer(s).diarize(buf)
                result["turns"][f"{sweep['track']}@{float(th):.2f}"] = [
                    [t.start_ms, t.end_ms, int(t.speaker)] for t in turns
                ]
        result["metrics"] = {"seconds": round(time.perf_counter() - started, 1),
                             "peak_mb": peak_mb()}  # fmt: skip
    except Exception as exc:  # noqa: BLE001
        result["error"] = type(exc).__name__
        result["metrics"] = {"peak_mb": peak_mb()}
    Path(out).write_text(json.dumps(result))


def run_child(target: Any, args: tuple[Any, ...], limit: float) -> bool:  # noqa: ANN401
    ctx = multiprocessing.get_context("spawn")
    child = ctx.Process(target=target, args=args)
    child.start()
    child.join(timeout=limit)
    if child.is_alive():
        child.kill()
        child.join()
        return False
    return child.exitcode == 0


# --- one job ----------------------------------------------------------------------------------


def decode_to(src: Path, dest: Path) -> float:
    from smriti_worker.voiceprint import decode

    with src.open("rb") as f:
        pcm = decode(f)
    np.save(dest, pcm)
    return len(pcm) / voice_clips.SAMPLE_RATE


def run_job(client: Client, job: dict[str, Any], settings: Settings, progress: Progress,
            threads: int, limit: float) -> None:  # fmt: skip
    stop = threading.Event()
    lost = threading.Event()

    def beat() -> None:
        while not stop.wait(max(5.0, float(job.get("heartbeat_seconds") or 30) / 2)):
            try:
                if not client.heartbeat(job):
                    lost.set()
                    return
            except httpx.HTTPError:
                continue

    threading.Thread(target=beat, daemon=True).start()
    work = job["work"]
    t0 = time.perf_counter()
    metrics: dict[str, Any] = {"models": {}}
    try:
        with tempfile.TemporaryDirectory(prefix="voice-host-") as tmp:
            folder = Path(tmp)
            audio = 0.0
            for i, track in enumerate(job["tracks"]):
                raw = folder / f"{i}.audio"
                client.download(job, track["track_id"], raw)
                audio += decode_to(raw, folder / f"{i}.npy")
                raw.unlink()
            n = len(job["tracks"])
            progress("tracks", tracks=n, audio_seconds=round(audio, 1))
            for model in work.get("models", []):
                if lost.is_set():
                    raise RuntimeError("stopped by the app")
                out = folder / "out.json"
                started = time.perf_counter()
                ok = run_child(model_child, (model, work, tmp, n, str(out), threads), limit)
                result = json.loads(out.read_text()) if out.is_file() else {}
                out.unlink(missing_ok=True)
                row = dict(result.get("metrics") or {})
                row["wall_seconds"] = round(time.perf_counter() - started, 1)
                if not ok or "error" in result:
                    row["failed"] = 1
                    progress("model failed", index=len(metrics["models"]),
                             peak_mb=row.get("peak_mb"))  # fmt: skip
                for part in result.get("parts", []):
                    row[f"rtf_{part['pre']}"] = part.pop("rtf")
                    row[f"audio_seconds_{part['pre']}"] = part.pop("audio_seconds")
                    client.post(job, "part", {"model": model["name"], "metrics": row, **part})
                metrics["models"][model["name"]] = row
                progress("model", name=model["name"], **row)
            if work.get("sweeps"):
                out = folder / "sweep.json"
                run_child(sweep_child, (work, tmp, n, str(out), threads), limit)
                result = json.loads(out.read_text()) if out.is_file() else {}
                client.post(job, "part", {"model": "sweep", "features": result.get("turns", {}),
                                          "metrics": result.get("metrics", {})})  # fmt: skip
                metrics["sweep"] = result.get("metrics", {})
                progress("sweep", **(result.get("metrics") or {}))
        metrics["seconds"] = round(time.perf_counter() - t0, 1)
        client.post(job, "done", {"metrics": metrics})
        progress("done", seconds=metrics["seconds"])
    except Exception as exc:
        progress("failed", error=type(exc).__name__)
        with contextlib.suppress(httpx.HTTPError):
            client.post(job, "fail", {"error": type(exc).__name__})
    finally:
        stop.set()


def main(once: bool = False, progress_path: str | None = None) -> int:
    settings = get_settings()
    if settings.voice_host_token is None or not settings.voice_host_app_url:
        raise SystemExit("VOICE_HOST_TOKEN and VOICE_HOST_APP_URL must be set")
    client = Client(settings.voice_host_app_url, settings.voice_host_token.get_secret_value())
    progress = Progress(progress_path)
    progress("ready", threads=settings.voice_host_threads)
    while True:
        try:
            job = client.claim()
        except httpx.HTTPError as exc:
            progress("claim failed", error=type(exc).__name__)
            time.sleep(30)
            continue
        if job is None:
            if once:
                return 0
            time.sleep(15)
            continue
        progress("claimed", tracks=len(job["tracks"]), models=len(job["work"].get("models", [])),
                 clips=sum(len(v) for v in job["work"].get("groups", {}).values()))  # fmt: skip
        run_job(client, job, settings, progress, settings.voice_host_threads,
                settings.voice_eval_model_seconds)  # fmt: skip
        if once:
            return 0


# --- tests: the host's work done in this process ----------------------------------------------


def run_in_process(
    sessions: Any,  # noqa: ANN401
    storage: Any,  # noqa: ANN401
    settings: Settings,
    queue: Any,  # noqa: ANN401
    embedder_for: Any,  # noqa: ANN401 - name -> an object with embed / seconds_in / seconds_spent
    cohort_for: Any,  # noqa: ANN401 - name -> public cohort matrix
    sweep: Any = None,  # noqa: ANN401 - (pcm, threshold) -> [[start_ms, end_ms, speaker]]
) -> str | None:
    """What the R730 runner does, without HTTP or child processes (tests): claim the
    voice_embed job, embed its clips, store the parts, finish (queues voice_score)."""
    from smriti_backend.jobs import Job
    from smriti_backend.voice_host import service
    from smriti_worker.voiceprint import decode

    claimed = queue.claim_next(only_stages=[service.STAGE])
    if claimed is None:
        return None
    with sessions() as db:
        payload = dict(db.get(Job, claimed.id).payload)
    work = payload["host"]
    keys = payload["private"]["track_keys"]
    tracks = []
    for t in work["tracks"]:
        with storage.open(keys[t["id"]]) as f:
            tracks.append(decode(f))
    for model in work["models"]:
        e = embedder_for(model["name"])
        for part in model_parts(model, work, tracks, e, cohort_for(model["name"])):
            metrics = {"peak_mb": 1.0, "rtf": part.pop("rtf"),
                       "audio_seconds": part.pop("audio_seconds")}  # fmt: skip
            body = {"model": model["name"], "metrics": metrics, **part}
            with sessions.begin() as db:
                job = db.get(Job, claimed.id, with_for_update=True)
                service.add_part(db, storage, settings, job, json.dumps(body).encode())
    if work.get("sweeps"):
        turns = {}
        for sw in work["sweeps"]:
            for th in sw["thresholds"]:
                turns[f"{sw['track']}@{float(th):.2f}"] = (
                    sweep(tracks[int(sw["track"])], float(th)) if sweep else []
                )
        body = {"model": "sweep", "pre": "none", "keys": [], "dim": 0, "vectors": "",
                "cohort_rows": 0, "cohort": "", "features": turns, "metrics": {}}  # fmt: skip
        with sessions.begin() as db:
            job = db.get(Job, claimed.id, with_for_update=True)
            service.add_part(db, storage, settings, job, json.dumps(body).encode())
    with sessions.begin() as db:
        job = db.get(Job, claimed.id, with_for_update=True)
        return str(service.finish(db, queue, job))

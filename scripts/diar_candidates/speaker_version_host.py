"""A new speaker version on the R730 host (plan 10.58): claims `diarize_candidate` jobs
from the app with the Indic worker's service token, fetches the meeting's tracks while
holding the lease, runs pyannote speaker-diarization-community-1 fully offline (models
from the local cache, network blocked inside this process), and sends back the turns:
times and anonymous speaker numbers only. The saved speaker count is a target, never a
cap: the pipeline runs free first and is re-run with at least that many speakers only
when it found fewer.

Run in the diar-candidates environment (pyannote.audio 4.2.0):

    cd ~/conversational_intelligence/diar-candidates
    env -u HF_TOKEN HF_HUB_OFFLINE=1 .venv/bin/python speaker_version_host.py \
        --cache ./hf --progress ~/conversational_intelligence/logs/speaker-version.log

Progress lines (numbers only) go to --progress and stdout. Audio is kept in a temporary
folder only while a job runs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import resource
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

MODEL = "pyannote/speaker-diarization-community-1"
REVISION = "3533c8cf8e"
API = "/api/worker/transcription"
SAMPLE_RATE = 16000


def env_file(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


class Progress:
    def __init__(self, path: str) -> None:
        self.path = Path(os.path.expanduser(path))
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def __call__(self, event: str, **data: object) -> None:
        line = f"{datetime.now(UTC).isoformat(timespec='seconds')} {event} {json.dumps(data)}"
        print(line, flush=True)
        with self.path.open("a") as f:
            f.write(line + "\n")


class App:
    def __init__(self, base: str, token: str) -> None:
        self.base = base.rstrip("/")
        self.token = token

    def call(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        lease: str | None = None,
        timeout: float = 120,
    ) -> tuple[int, bytes]:
        headers = {"Authorization": f"Bearer {self.token}"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if lease:
            headers["X-Lease-Token"] = lease
        req = urllib.request.Request(
            self.base + API + path, data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
        except OSError:  # the app is away or slow: the caller tries again
            return 0, b""

    def download(self, path: str, lease: str, dest: Path) -> None:
        req = urllib.request.Request(
            self.base + API + path,
            headers={"Authorization": f"Bearer {self.token}", "X-Lease-Token": lease},
        )
        with urllib.request.urlopen(req, timeout=600) as r, dest.open("wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)


def decode(path: Path):  # noqa: ANN201
    import av
    import numpy as np
    import torch

    chunks = []
    with av.open(str(path)) as container:
        stream = next(s for s in container.streams if s.type == "audio")
        resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
        for frame in container.decode(stream):
            for res in resampler.resample(frame):
                chunks.append(res.to_ndarray().reshape(-1))
    return torch.from_numpy(np.concatenate(chunks).astype("float32")).unsqueeze(0)


def full_revision(cache: str) -> str:
    folder = Path(cache) / ("models--" + MODEL.replace("/", "--")) / "snapshots"
    for p in folder.iterdir():
        if p.name.startswith(REVISION):
            return p.name
    raise FileNotFoundError("community-1 is not in the local cache")


def turns_of(output: object) -> list[tuple[int, int, str]]:
    annotation = getattr(output, "speaker_diarization", output)
    return [
        (round(seg.start * 1000), round(seg.end * 1000), str(spk))
        for seg, _, spk in annotation.itertracks(yield_label=True)
    ]


def run_job(app: App, job: dict, pipe: object, threads: int, progress: Progress) -> None:
    job_id, lease = job["job_id"], job["lease_token"]
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(max(10.0, float(job.get("heartbeat_seconds") or 30))):
            code, body = app.call("POST", f"/jobs/{job_id}/heartbeat", {"lease_token": lease})
            if code == 200 and not json.loads(body or b"{}").get("continue", True):
                progress("lease_lost")
                stop.set()

    threading.Thread(target=beat, daemon=True).start()
    target = job.get("num_speakers_hint")
    turns: dict[str, list[list[int]]] = {}
    metrics: dict[str, object] = {"threads": threads, "target": target}
    cpu0, t0 = time.process_time(), time.perf_counter()
    audio_seconds = 0.0
    kept: list[Path] = []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            for track in job["tracks"]:
                source = track["source"]
                if job.get("meeting_type") == "online" and source == "mic":
                    continue  # the person recording ("Me"), never diarized
                dest = Path(tmp) / f"{source}.audio"
                app.download(f"/jobs/{job_id}/tracks/{track['track_id']}", lease, dest)
                digest = hashlib.sha256(dest.read_bytes()).hexdigest()
                # Times and voice numbers of this very audio, if it was separated before
                # and the app could not take the result (no audio, names or text).
                saved = Path(progress.path).parent / f"turns-{digest[:32]}-{target or 0}.json"
                if saved.exists():
                    turns[source] = json.loads(saved.read_text())
                    dest.unlink()
                    kept.append(saved)
                    progress("reused", source=source)
                    continue
                waveform = decode(dest)
                dest.unlink()
                seconds = waveform.shape[1] / SAMPLE_RATE
                audio_seconds += seconds
                progress("separating", source=source, audio_seconds=round(seconds, 1))
                started = time.perf_counter()
                out = turns_of(pipe({"waveform": waveform, "sample_rate": SAMPLE_RATE}))
                found = len({t[2] for t in out})
                metrics[f"{source}_voices_free"] = found
                metrics[f"{source}_free_seconds"] = round(time.perf_counter() - started, 1)
                progress(
                    "separated",
                    source=source,
                    voices=found,
                    seconds=metrics[f"{source}_free_seconds"],
                )
                if target and found < int(target):
                    started = time.perf_counter()
                    out = turns_of(
                        pipe(
                            {"waveform": waveform, "sample_rate": SAMPLE_RATE},
                            min_speakers=int(target),
                        )
                    )
                    metrics[f"{source}_voices_target"] = len({t[2] for t in out})
                    metrics[f"{source}_target_seconds"] = round(time.perf_counter() - started, 1)
                    progress(
                        "re-separated with the target",
                        source=source,
                        target=target,
                        voices=metrics[f"{source}_voices_target"],
                    )
                index = {spk: i for i, spk in enumerate(dict.fromkeys(t[2] for t in out))}
                turns[source] = [[s, e, index[spk]] for s, e, spk in out if e > s]
                saved.write_text(json.dumps(turns[source]))
                kept.append(saved)
        wall = time.perf_counter() - t0
        cpu = time.process_time() - cpu0
        metrics.update(
            audio_seconds=round(audio_seconds, 1),
            wall_seconds=round(wall, 1),
            cpu_seconds=round(cpu, 1),
            rtf=round(wall / audio_seconds, 4) if audio_seconds else None,
            cpu_seconds_per_audio_hour=round(cpu / audio_seconds * 3600, 1)
            if audio_seconds
            else None,
            peak_memory_mb=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
        )
        for wait in (20, 60, 120, 300, 0):
            code, body = app.call(
                "POST",
                f"/jobs/{job_id}/diarization",
                {"lease_token": lease, "model": MODEL, "turns": turns, "metrics": metrics},
            )
            if code and code < 500 or not wait:
                break
            time.sleep(wait)  # still beating, so the lease holds
        progress("sent", status=code, **metrics)
        if not 200 <= code < 300:
            raise RuntimeError(f"result refused: {code} {body[:200]!r}")
        for path in kept:  # the app has it
            path.unlink(missing_ok=True)
    except Exception as exc:
        progress("failed", error=type(exc).__name__)
        app.call(
            "POST",
            f"/jobs/{job_id}/fail",
            {
                "lease_token": lease,
                "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                "retryable": False,
            },
        )
    finally:
        stop.set()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", required=True)
    ap.add_argument("--progress", required=True)
    ap.add_argument("--env", default="~/conversational_intelligence/indic-worker/.env")
    ap.add_argument("--threads", type=int, default=24)
    ap.add_argument("--wait-minutes", type=float, default=90)
    ap.add_argument("--jobs", type=int, default=1)
    args = ap.parse_args()
    progress = Progress(args.progress)
    if os.environ.get("HF_HUB_OFFLINE") != "1" or os.environ.get("HF_TOKEN"):
        print("start with HF_HUB_OFFLINE=1 and no HF_TOKEN (fully offline)", file=sys.stderr)
        return 2
    values = env_file(Path(os.path.expanduser(args.env)))
    app = App(values["INDIC_WORKER_APP_URL"], values["INDIC_WORKER_TOKEN"])
    import torch
    from pyannote.audio import Pipeline

    torch.set_num_threads(args.threads)
    # The models load from disk; the app is the only host this process talks to.
    host = app.base.split("/")[2]
    real_connect = socket.socket.connect

    def connect(sock: socket.socket, address: object) -> object:
        if isinstance(address, tuple) and address[0] not in _allowed(host):
            raise OSError("network blocked: only the Smriti app")
        return real_connect(sock, address)

    socket.socket.connect = connect  # type: ignore[method-assign]
    pipe = Pipeline.from_pretrained(MODEL, revision=full_revision(args.cache), cache_dir=args.cache)
    progress("ready", model=MODEL, threads=args.threads)
    done = 0
    deadline = time.time() + args.wait_minutes * 60
    while done < args.jobs and time.time() < deadline:
        code, body = app.call("POST", "/claim?stage=diarize_candidate")
        if code == 204:
            time.sleep(15)
            continue
        if code != 200:
            progress("claim_refused", status=code)
            time.sleep(30)
            continue
        job = json.loads(body)
        progress("claimed", tracks=len(job["tracks"]), target=job.get("num_speakers_hint"))
        run_job(app, job, pipe, args.threads, progress)
        done += 1
    progress("exit", jobs=done)
    return 0


_ALLOWED: dict[str, set[str]] = {}


def _allowed(host: str) -> set[str]:
    if host not in _ALLOWED:
        _ALLOWED[host] = {info[4][0] for info in socket.getaddrinfo(host, 443)}
    return _ALLOWED[host]


if __name__ == "__main__":
    sys.exit(main())

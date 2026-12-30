"""The Indic worker (10.17): Indic-Transcribe core (float32, pinned revision) on the
R730 host, under the project user (no sudo; a user systemd service like Ollama).
Batch mode: it asks the app for work over HTTPS with its service token.

    python -m smriti_worker indic-worker          # run forever
    python -m smriti_worker indic-worker --once   # at most one job (checks)

For each job: download the tracks (only while it holds the job's lease), diarize each
track (the same sherpa-onnx models as the app), cut it into speaker turns (same
speaker merged across short gaps, padded by INDIC_WORKER_PAD_MS, at most
INDIC_WORKER_MAX_CUT_SECONDS including the padding), transcribe every cut on its own,
and make one embedding per speaker (the enrollment model, so the app can compare it
with voiceprints). The result goes back to the app; the audio files are deleted when
the job ends, whatever happened. Nothing is written anywhere else.

A heartbeat renews the lease; when the app answers "stop" (cancelled, time limit,
handed over) the job is abandoned at the next cut, within seconds. Errors are
reported as their type and a short reason, never with meeting text.
"""

import contextlib
import logging
import os
import resource
import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from smriti_backend.settings import Settings, get_settings
from smriti_worker.asr import SAMPLE_RATE
from smriti_worker.diarization import Diarizer, IsolatedDiarizer, SpeakerTurn
from smriti_worker.loudness import normalize
from smriti_worker.turn_cuts import Cut, plan_cuts
from smriti_worker.windowed import build_diarizer

logger = logging.getLogger(__name__)

API = "/api/worker/transcription"
EVAL_STAGE = "transcribe_indic_eval"
# A cut shorter than this has nothing to transcribe.
MIN_CUT_MS = 300


class Stopped(Exception):
    """The app told this worker to stop the job."""


@dataclass
class Job:
    data: dict[str, Any]

    @property
    def id(self) -> str:
        return str(self.data["job_id"])

    @property
    def lease(self) -> str:
        return str(self.data["lease_token"])


class Memory(threading.Thread):
    """Peak resident memory of this process while a job runs (sampled)."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.peak_kb = 0
        self._stop = threading.Event()

    @staticmethod
    def rss_kb() -> int:
        try:
            for line in Path("/proc/self/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
        except OSError:
            pass
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss

    def run(self) -> None:
        while not self._stop.wait(0.5):
            self.peak_kb = max(self.peak_kb, self.rss_kb())

    def stop(self) -> float:
        self._stop.set()
        self.peak_kb = max(self.peak_kb, self.rss_kb())
        return round(self.peak_kb / 1024, 1)


class Client:
    def __init__(self, settings: Settings) -> None:
        if settings.indic_worker_token is None:
            raise SystemExit("INDIC_WORKER_TOKEN is not set")
        self.base_url = settings.indic_worker_app_url.rstrip("/")
        self.token = settings.indic_worker_token.get_secret_value()
        self._http = httpx.Client(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {self.token}"},
            timeout=httpx.Timeout(60.0, read=600.0),
        )

    def claim(self, stage: str | None = None) -> Job | None:
        r = self._http.post(f"{API}/claim", params={"stage": stage} if stage else None)
        if r.status_code == 204:
            return None
        r.raise_for_status()
        return Job(r.json())

    def words(self, job: Job) -> list[str]:
        """A transliteration job's words (10.29)."""
        r = self._http.get(f"{API}/jobs/{job.id}/words", headers={"X-Lease-Token": job.lease})
        r.raise_for_status()
        return list(r.json()["words"])

    def transliteration(self, job: Job, model: str, candidates: dict[str, list[str]]) -> None:
        r = self._http.post(
            f"{API}/jobs/{job.id}/transliteration",
            json={"lease_token": job.lease, "model": model, "candidates": candidates},
        )
        r.raise_for_status()

    def download(self, job: Job, track_id: str, to: Path) -> None:
        with self._http.stream(
            "GET", f"{API}/jobs/{job.id}/tracks/{track_id}", headers={"X-Lease-Token": job.lease}
        ) as r:
            r.raise_for_status()
            with to.open("wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)

    def live_state(self, job: Job) -> dict[str, Any]:
        """A live job (10.23): chunks received per source, whether the recording is
        complete, and its finished tracks."""
        r = self._http.get(f"{API}/jobs/{job.id}/live", headers={"X-Lease-Token": job.lease})
        r.raise_for_status()
        return dict(r.json())

    def live_chunks(self, job: Job, source: str, start: int, end: int, to: Path) -> None:
        """Chunks start..end-1 of a source, appended to `to` (chunk 0 holds the header)."""
        with self._http.stream(
            "GET",
            f"{API}/jobs/{job.id}/live/{source}/chunks",
            params={"start": start, "end": end},
            headers={"X-Lease-Token": job.lease},
        ) as r:
            r.raise_for_status()
            with to.open("ab") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)

    def heartbeat(self, job: Job) -> bool:
        r = self._http.post(f"{API}/jobs/{job.id}/heartbeat", json={"lease_token": job.lease})
        r.raise_for_status()
        return bool(r.json().get("continue"))

    def result(self, job: Job, body: dict[str, Any]) -> None:
        r = self._http.post(
            f"{API}/jobs/{job.id}/result", json={"lease_token": job.lease, **body}, timeout=600
        )
        r.raise_for_status()

    def evaluation(self, job: Job, body: dict[str, Any]) -> None:
        r = self._http.post(
            f"{API}/jobs/{job.id}/evaluation", json={"lease_token": job.lease, **body}, timeout=120
        )
        r.raise_for_status()

    def diarization(self, job: Job, model: str, turns: dict, metrics: dict) -> None:
        """A new speaker version's turns (10.72): times and speaker numbers only."""
        r = self._http.post(
            f"{API}/jobs/{job.id}/diarization",
            json={"lease_token": job.lease, "model": model, "turns": turns, "metrics": metrics},
        )
        r.raise_for_status()

    def fail(self, job: Job, error: str, retryable: bool) -> None:
        self._http.post(
            f"{API}/jobs/{job.id}/fail",
            json={"lease_token": job.lease, "error": error[:2000], "retryable": retryable},
        )


def beat_loop(
    base_url: str,
    token: str,
    job_id: str,
    lease: str,
    every: float,
    stopped: Any,  # noqa: ANN401 - a multiprocessing Event
    done: Any,  # noqa: ANN401
    parent_pid: int,
    transport: httpx.BaseTransport | None = None,
) -> None:
    """Renew the job's lease every `every` seconds until `done`; set `stopped` when
    the app says stop. Runs in its own process: the models (sherpa-onnx, torch) can
    hold Python's lock for minutes, which starved a heartbeat thread (the app then
    took the job back as if the worker had died)."""
    with httpx.Client(
        base_url=base_url,
        headers={"Authorization": f"Bearer {token}"},
        timeout=30.0,
        transport=transport,
    ) as http:
        while not done.wait(every):
            if os.getppid() != parent_pid:
                return  # the worker is gone
            try:
                r = http.post(f"{API}/jobs/{job_id}/heartbeat", json={"lease_token": lease})
                r.raise_for_status()
                if not r.json().get("continue"):
                    stopped.set()
                    return
            except httpx.HTTPError as exc:
                logger.warning("job %s: heartbeat failed (%s); will retry", job_id, exc)


class Heartbeat:
    """The job's heartbeat in a separate process (see `beat_loop`)."""

    def __init__(self, client: Client, job: Job, every: float) -> None:
        import multiprocessing

        self.job = job
        context = multiprocessing.get_context("spawn")
        self.stopped = context.Event()  # the app said stop
        self._done = context.Event()
        self._process = context.Process(
            target=beat_loop,
            args=(
                client.base_url,
                client.token,
                job.id,
                job.lease,
                every,
                self.stopped,
                self._done,
                os.getpid(),
            ),  # fmt: skip
            name=f"heartbeat-{job.id}",
            daemon=True,
        )

    def start(self) -> None:
        self._process.start()

    def check(self) -> None:
        if self.stopped.is_set():
            raise Stopped(f"job {self.job.id}: the app asked to stop")

    def end(self) -> None:
        self._done.set()
        self._process.join(10)
        if self._process.is_alive():
            self._process.terminate()


class Engines:
    """The models, loaded once per process."""

    def __init__(self, settings: Settings) -> None:
        from smriti_worker.candidates.indic import IndicTranscribeTranscriber
        from smriti_worker.voiceprint import VoiceprintExtractor

        self.settings = settings
        self.asr = IndicTranscribeTranscriber(settings, "core")
        self.diarizer = IsolatedDiarizer(settings)  # a live meeting's windows
        self.whole = build_diarizer(settings)  # a finished recording (10.73)
        self.voices = VoiceprintExtractor(settings)
        # 10.70: tells people apart in live meetings (the voiceprint model cannot).
        self.separation = (
            VoiceprintExtractor(settings, settings.live_cluster_model)
            if settings.live_cluster_model
            else None
        )
        if self.separation is None:
            logger.warning(
                "LIVE_CLUSTER_MODEL is not set: live meetings are separated with the "
                "voiceprint model, which puts different people into one speaker"
            )

    def load(self) -> None:
        self.asr.load()


def _turns_of(diarizer: Diarizer, path: Path, target: int | None = None) -> list[SpeakerTurn]:
    with path.open("rb") as f:
        if target:
            return diarizer.diarize(f, num_speakers=target)
        return diarizer.diarize(f)


def _speaker_audio(pcm: Any, turns: list[SpeakerTurn], speaker: int, max_seconds: float) -> Any:  # noqa: ANN401
    import numpy as np

    per_ms = SAMPLE_RATE // 1000
    parts, total = [], 0
    for t in sorted(turns, key=lambda t: t.start_ms):
        if t.speaker != speaker:
            continue
        piece = pcm[t.start_ms * per_ms : t.end_ms * per_ms]
        parts.append(piece)
        total += len(piece)
        if total >= max_seconds * SAMPLE_RATE:
            break
    joined = np.concatenate(parts) if parts else pcm[:0]
    return joined[: int(max_seconds * SAMPLE_RATE)]


def process(job: Job, client: Client, engines: Engines, beat: Heartbeat, folder: Path) -> dict:
    """Everything for one job; returns the result body."""
    from smriti_worker.candidates.base import decode_pcm

    s = engines.settings
    d = job.data
    pad = int(d["pad_ms"])
    max_ms = int(d["max_cut_seconds"] * 1000) - 2 * pad
    online = d["meeting_type"] == "online"
    timings = {"download_seconds": 0.0, "diarization_seconds": 0.0, "recognition_seconds": 0.0,
               "embedding_seconds": 0.0}  # fmt: skip
    tracks_out = []
    cuts_total = 0
    boosted = 0
    audio_seconds = 0.0
    for track in d["tracks"]:
        beat.check()
        path = folder / f"{track['track_id']}.audio"
        started = time.monotonic()
        client.download(job, track["track_id"], path)
        timings["download_seconds"] += time.monotonic() - started
        beat.check()
        started = time.monotonic()
        hint = d.get("num_speakers_hint")
        target = (max(1, hint - 1) if online else hint) if hint else None
        turns = _turns_of(engines.whole, path, target)
        timings["diarization_seconds"] += time.monotonic() - started
        with path.open("rb") as f:
            pcm = decode_pcm(f)
        duration_ms = len(pcm) * 1000 // SAMPLE_RATE
        audio_seconds += duration_ms / 1000
        from smriti_worker.indic_live import handled_at

        handled = handled_at(engines.whole, 0, duration_ms)
        cuts: list[Cut] = [
            c
            for c in plan_cuts(turns, pcm, pad_ms=pad, gap_ms=int(d["merge_gap_ms"]), max_ms=max_ms)
            if c.end_ms - c.start_ms >= MIN_CUT_MS
        ]
        cuts_total += len(cuts)
        started = time.monotonic()
        # WORKER_PARALLEL cuts at once (10.23); a cancelled job stops within one cut.
        # Each cut is brought to a common loudness before it is heard (10.21).
        from smriti_worker.indic_live import transcribe_pieces

        pieces, _, louder = transcribe_pieces(
            engines, pcm, cuts, offset_ms=0, embed=False, check=beat.check
        )
        boosted += louder
        segments = [
            {**seg, "speaker": cut.speaker}
            for cut, piece in zip(cuts, pieces, strict=True)
            for seg in piece.segments
        ]
        recognition = time.monotonic() - started
        timings["recognition_seconds"] += recognition
        speakers = []
        if not (online and track["source"] == "mic"):  # the person recording: "Me"
            started = time.monotonic()
            for speaker in sorted({t.speaker for t in turns}):
                beat.check()
                audio = _speaker_audio(pcm, turns, speaker, float(d["max_speaker_seconds"]))
                seconds = len(audio) / SAMPLE_RATE
                if seconds < s.speaker_match_min_seconds:
                    continue
                vector = engines.voices.embed(audio)
                if vector is not None:
                    speakers.append({"speaker": speaker, "seconds": round(seconds, 1),
                                     "embedding": vector})  # fmt: skip
            timings["embedding_seconds"] += time.monotonic() - started
        tracks_out.append(
            {
                "track_id": track["track_id"],
                "source": track["source"],
                "language": s.candidate_language,
                "duration_ms": duration_ms,
                "recognition_ms": round(recognition * 1000),
                "segments": segments,
                "turns": [
                    {"start_ms": t.start_ms, "end_ms": t.end_ms, "speaker": t.speaker}
                    for t in turns
                ],  # fmt: skip
                "speakers": speakers,
                "handled_windows": handled,
            }
        )
        path.unlink(missing_ok=True)
    return {
        "model": engines.asr.model_name,
        "diarization_model": engines.whole.model_name,
        "embedding_model": engines.voices.model_name,
        "tracks": tracks_out,
        "metrics": {
            **{k: round(v, 2) for k, v in timings.items()},
            "audio_seconds": round(audio_seconds, 2),
            "cuts": cuts_total,
            "cuts_boosted": boosted,
            "threads": _threads(s),
        },
    }


def _threads(settings: Settings) -> int:
    try:
        import torch

        return int(torch.get_num_threads())
    except ImportError:  # pragma: no cover
        return int(settings.candidate_threads or os.cpu_count() or 1)


def transcribe_cuts(
    engines: Engines,
    pcm: Any,  # noqa: ANN401 - int16 samples
    cuts: list[Cut],
    beat: Heartbeat,
    enhancer: Any = None,  # noqa: ANN401
) -> tuple[list[str], float]:
    """Text of every cut (for the enhancement trial) and the seconds it took."""
    s = engines.settings
    per_ms = SAMPLE_RATE // 1000
    started = time.monotonic()
    texts = []
    for cut in cuts:
        beat.check()
        piece = pcm[cut.start_ms * per_ms : cut.end_ms * per_ms]
        if enhancer is not None:
            piece = enhancer(piece)
        if s.indic_worker_loudness_target_dbfs is not None:
            piece = normalize(
                piece, s.indic_worker_loudness_target_dbfs, s.indic_worker_max_gain_db
            )
        texts += [seg.text for seg in engines.asr._decode_piece(piece, cut.start_ms * per_ms, 0)]
    return texts, time.monotonic() - started


def evaluate_enhancement(job: Job, client: Client, engines: Engines) -> str:
    """The enhancement trial on one meeting (10.21): diarize once, transcribe the same
    speaker turns without and with DeepFilterNet, and report numbers only."""
    from smriti_worker.candidates.base import decode_pcm
    from smriti_worker.enhance import Enhancer, agreement, summary

    beat = Heartbeat(client, job, max(5.0, float(job.data.get("heartbeat_seconds", 30)) / 2))
    beat.start()
    folder = Path(tempfile.mkdtemp(prefix="smriti-indic-eval-"))
    d = job.data
    try:
        enhancer = Enhancer()
        pad = int(d["pad_ms"])
        max_ms = int(d["max_cut_seconds"] * 1000) - 2 * pad
        tracks = []
        for track in d["tracks"]:
            path = folder / f"{track['track_id']}.audio"
            client.download(job, track["track_id"], path)
            turns = _turns_of(engines.diarizer, path, d.get("num_speakers_hint"))
            with path.open("rb") as f:
                pcm = decode_pcm(f)
            path.unlink(missing_ok=True)
            cuts = [
                c
                for c in plan_cuts(
                    turns, pcm, pad_ms=pad, gap_ms=int(d["merge_gap_ms"]), max_ms=max_ms
                )
                if c.end_ms - c.start_ms >= MIN_CUT_MS
            ]
            plain, plain_s = transcribe_cuts(engines, pcm, cuts, beat)
            clean, clean_s = transcribe_cuts(engines, pcm, cuts, beat, enhancer)
            a, b = " ".join(plain), " ".join(clean)
            tracks.append(
                {
                    "source": track["source"],
                    "audio_seconds": round(len(pcm) / SAMPLE_RATE, 1),
                    "cuts": len(cuts),
                    "plain": {**summary(a), "seconds": round(plain_s, 1)},
                    "deepfilternet": {**summary(b), "seconds": round(clean_s, 1)},
                    "agreement_between": agreement(a, b),
                }
            )
        beat.check()
        client.evaluation(job, {"model": engines.asr.model_name, "tracks": tracks})
        return "done"
    except Stopped:
        return "stopped"
    except Exception as exc:  # noqa: BLE001 - reported by type only
        logger.exception("evaluation job %s failed", job.id)
        with contextlib.suppress(httpx.HTTPError):
            client.fail(job, f"{type(exc).__name__}", False)
        return "failed"
    finally:
        beat.end()
        shutil.rmtree(folder, ignore_errors=True)


def run_job(job: Job, client: Client, engines: Engines) -> str:
    """One job, start to end; returns how it ended."""
    beat = Heartbeat(client, job, max(5.0, float(job.data.get("heartbeat_seconds", 30)) / 2))
    beat.start()
    memory = Memory()
    memory.start()
    folder = Path(tempfile.mkdtemp(prefix="smriti-indic-"))
    started = time.monotonic()
    try:
        if job.data.get("live"):
            from smriti_worker.indic_live import run_live

            body = run_live(job, client, engines, beat, folder)
        else:
            body = process(job, client, engines, beat, folder)
        body["metrics"]["total_seconds"] = round(time.monotonic() - started, 2)
        body["metrics"]["peak_memory_mb"] = memory.stop()
        if body["metrics"]["audio_seconds"]:
            body["metrics"]["real_time_factor"] = round(
                body["metrics"]["recognition_seconds"] / body["metrics"]["audio_seconds"], 3
            )
        beat.check()
        client.result(job, body)
        logger.info(
            "job %s: done (%.0f s audio, %.0f s recognition)",
            job.id,
            body["metrics"]["audio_seconds"],
            body["metrics"]["recognition_seconds"],
        )
        return "done"
    except Stopped:
        logger.info("job %s: stopped (cancelled or handed over)", job.id)
        return "stopped"
    except Exception as exc:  # noqa: BLE001 - reported to the app by type only
        logger.exception("job %s failed", job.id)
        retryable = not isinstance(exc, (ValueError, FileNotFoundError))
        with contextlib.suppress(httpx.HTTPError):
            client.fail(job, f"{type(exc).__name__}", retryable)
        return "failed"
    finally:
        memory.stop()
        beat.end()
        shutil.rmtree(folder, ignore_errors=True)


_xlit: Any = None


def transliterate(client: Client, settings: Settings) -> bool:
    """Claim and run one transliteration job; False when there is none."""
    global _xlit
    from smriti_worker.xlit import XlitChild, run_transliteration

    try:
        job = client.claim("transliterate")
    except httpx.HTTPError as exc:
        logger.warning("claim failed (%s)", exc)
        return False
    if job is None:
        return False
    try:
        if _xlit is None:
            _xlit = XlitChild(settings.xlit_python)
        logger.info(
            "transliteration job %s: %s", job.id, run_transliteration(job, client, settings, _xlit)
        )
    except Exception as exc:  # noqa: BLE001 - reported to the app, the worker goes on
        logger.exception("transliteration job %s failed", job.id)
        if _xlit is not None:
            _xlit.close()
            _xlit = None
        with contextlib.suppress(httpx.HTTPError):
            client.fail(job, type(exc).__name__, retryable=True)
    return True


def main(once: bool = False, evaluate: bool = False) -> int:
    """Claim and run jobs; with `evaluate`, only enhancement-trial jobs (10.21)."""
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    settings = get_settings()
    client = Client(settings)
    engines = Engines(settings)
    logger.info("loading %s", engines.asr.model_name)
    engines.load()
    logger.info("Indic worker ready; asking %s for work", settings.indic_worker_app_url)
    while True:
        try:
            job = client.claim(EVAL_STAGE if evaluate else None)
        except httpx.HTTPError as exc:
            logger.warning("claim failed (%s); retrying", exc)
            job = None
        if job is not None:
            logger.info("job %s: claimed (%d track(s))", job.id, len(job.data["tracks"]))
            if evaluate:
                logger.info(
                    "evaluation job %s: %s", job.id, evaluate_enhancement(job, client, engines)
                )
            else:
                run_job(job, client, engines)
        elif not evaluate and settings.xlit_python and transliterate(client, settings):
            continue  # the Roman view (10.29), between meetings
        elif once:
            return 0
        if once and job is not None:
            return 0
        if job is None:
            time.sleep(settings.indic_worker_poll_seconds)


def new_token() -> str:
    """A fresh token (for `eko_deploy.py`): 48 random bytes, URL-safe."""
    import secrets

    return "swt_" + secrets.token_urlsafe(48) + "_" + uuid.uuid4().hex[:8]

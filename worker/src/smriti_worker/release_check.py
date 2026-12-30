"""The check on real recordings before any change to transcription or speaker separation
goes live (plan 10.79; the product owner's rule of 30-Dec, after a change that had only
been tried on short and public audio stopped a real 63-minute meeting four times).

`python -m smriti_worker release-check <passed.json>`, on the R730 only
(scripts/release_check.py). What it runs on are short excerpts Smriti itself keeps, sealed
and tied to their meetings (`smriti_backend.test_excerpts`, 10.80), fetched with a token
of their own into the service's memory-backed folder, which goes when it ends:
- windows of sound that once ended the separation library must come through with speech;
- the other excerpts go through the worker's own code, from the file to the result the app
  accepts; one of them also as a live meeting.

Prints numbers only, never what was said. `passed.json` names the code (`fingerprint`) the
check passed for; `deploy` and the Indic worker's `upload` refuse other code."""

import hashlib
import json
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from smriti_backend.settings import Settings
from smriti_worker.asr import SAMPLE_RATE

# The code between a recording and its transcript with speakers (repository paths).
WATCHED = (
    "worker/src/smriti_worker/asr.py",
    "worker/src/smriti_worker/candidates",
    "worker/src/smriti_worker/diar_child.py",
    "worker/src/smriti_worker/diarization.py",
    "worker/src/smriti_worker/indic_live.py",
    "worker/src/smriti_worker/indic_worker.py",
    "worker/src/smriti_worker/live.py",
    "worker/src/smriti_worker/loudness.py",
    "worker/src/smriti_worker/turn_cuts.py",
    "worker/src/smriti_worker/voiceprint.py",
    "worker/src/smriti_worker/windowed.py",
)
# Settings that change it without any code (the 29-Dec change was one).
WATCHED_SETTINGS = ("ASR_", "CANDIDATE_", "DIARIZATION_", "INDIC_WORKER_", "LIVE_")
MIN_RECORDINGS = 2


def fingerprint(root: Path) -> str:
    """One hash of the watched code and settings of a checkout."""
    digest = hashlib.sha256()
    for name in WATCHED:
        path = root / name
        files = sorted(path.rglob("*.py")) if path.is_dir() else [path]
        for f in files:
            digest.update(str(f.relative_to(root)).encode() + b"\0" + f.read_bytes() + b"\0")
    import tomllib

    env = tomllib.loads((root / "eko-deploy.toml").read_text())
    for name, value in sorted(_env_of(env).items()):
        if name.startswith(WATCHED_SETTINGS):
            digest.update(f"{name}={value}\0".encode())
    return digest.hexdigest()


def _env_of(data: Any) -> dict[str, Any]:  # noqa: ANN401
    """Every `env` table of eko-deploy.toml, wherever it is."""
    found: dict[str, Any] = {}
    if isinstance(data, dict):
        for key, value in data.items():
            if key == "env" and isinstance(value, dict):
                found.update(value)
            else:
                found.update(_env_of(value))
    elif isinstance(data, list):
        for value in data:
            found.update(_env_of(value))
    return found


class _Beat:
    def check(self) -> None:
        """Nobody cancels a check."""


class _Files:
    """Stands in for the app: hands over the recording from the folder."""

    def __init__(self, audio: Path, track_id: str) -> None:
        self.audio = audio
        self.track_id = track_id
        self.asked = 0

    def download(self, _job: Any, _track_id: str, path: Path) -> None:  # noqa: ANN401
        shutil.copyfile(self.audio, path)

    def live_state(self, _job: Any) -> dict[str, Any]:  # noqa: ANN401
        self.asked += 1
        return {
            "sources": {"mic": {"chunks": 1}},
            "complete": self.asked > 1,
            "tracks": [{"track_id": self.track_id, "source": "mic"}],
        }

    def live_chunks(self, _job: Any, _source: str, _a: int, _b: int, path: Path) -> None:  # noqa: ANN401
        shutil.copyfile(self.audio, path)


def problems(result: dict[str, Any], heard_s: float) -> list[str]:
    """What is wrong with a finished result (empty = the app would take it)."""
    from smriti_backend.remote_asr.api import ResultIn

    out = []
    ResultIn.model_validate({"lease_token": "check", **result})  # raises when refused
    for t in result["tracks"]:
        length = t["duration_ms"]
        spoken = sum(x["end_ms"] - x["start_ms"] for x in t["turns"]) / 1000
        if not t["segments"] or not any(s["text"].strip() for s in t["segments"]):
            out.append("no text")
        if not t["speakers"]:
            out.append("no speakers")
        if any(not 0 <= s["start_ms"] <= s["end_ms"] <= length + 1000 for s in t["segments"]):
            out.append("a line lies outside the recording")
        # Speech the separation lost never reaches the transcript.
        if heard_s >= 10 and spoken < 0.6 * heard_s:
            out.append(f"speakers cover only {spoken:.0f} s of {heard_s:.0f} s of speech")
    return out


def check_recording(engines: Any, audio: Path, folder: Path, live: bool) -> dict[str, Any]:  # noqa: ANN401
    from smriti_worker.candidates.base import decode_pcm
    from smriti_worker.indic_live import run_live
    from smriti_worker.indic_worker import Job, process
    from smriti_worker.voiceprint import speech_spans
    from smriti_worker.windowed import cut_settings

    s: Settings = engines.settings
    track_id = str(uuid.uuid4())
    job = Job(
        {
            "job_id": str(uuid.uuid4()),
            "lease_token": "check",
            "meeting_type": "in_room",
            "tracks": [{"track_id": track_id, "source": "mic"}],
            "max_speaker_seconds": s.speaker_match_max_seconds,
            **cut_settings(s),
        }
    )
    with audio.open("rb") as f:
        pcm = decode_pcm(f)
    heard = sum(b - a for a, b in speech_spans(pcm)) / SAMPLE_RATE
    started = time.monotonic()
    result = (run_live if live else process)(job, _Files(audio, track_id), engines, _Beat(), folder)
    track = result["tracks"][0]
    handled = track.get("handled_windows") or []
    return {
        "audio_s": round(len(pcm) / SAMPLE_RATE),
        "speech_s": round(heard),
        "took_s": round(time.monotonic() - started),
        "lines": len(track["segments"]),
        "speakers": len({t["speaker"] for t in track["turns"]}),
        "library_stopped": len(handled),
        "simple_separation": sum(h["how"] == "simple" for h in handled),
        "problems": problems(result, heard),
    }


def check_window(engines: Any, wav: Path) -> dict[str, Any]:  # noqa: ANN401
    before = engines.diarizer.crashes
    with wav.open("rb") as f:
        turns = engines.diarizer.diarize(f)
    handled = engines.diarizer.take_handled()
    return {
        "library_stopped": engines.diarizer.crashes - before,
        "handled": [h["how"] for h in handled],
        "turns": len(turns),
        "problems": [] if turns else ["no speech found"],
    }


def fetch(settings: Settings, folder: Path) -> int:
    """The app's excerpts into `folder` (memory only: RUNTIME_DIRECTORY is a tmpfs)."""
    import httpx

    if settings.release_check_token is None or not settings.indic_worker_app_url:
        raise SystemExit("RELEASE_CHECK_TOKEN and INDIC_WORKER_APP_URL are needed")
    head = {"Authorization": f"Bearer {settings.release_check_token.get_secret_value()}"}
    url = f"{settings.indic_worker_app_url.rstrip('/')}/api/worker/test-excerpts"
    with httpx.Client(headers=head, timeout=120) as client:
        listed = client.get(url).raise_for_status().json()
        for item in listed:
            own = folder / str(item["id"])[:8]
            own.mkdir(mode=0o700)
            sound = client.get(f"{url}/{item['id']}").raise_for_status().content
            (own / ("window.wav" if item["kind"] == "window" else "audio.wav")).write_bytes(sound)
    return len(listed)


def main(passed: Path, folder: Path | None) -> int:
    from smriti_backend.settings import get_settings

    settings = get_settings()
    if folder is not None:
        return 0 if run(folder, settings, Path.cwd(), passed) else 1
    import os

    memory = os.environ.get("RUNTIME_DIRECTORY")
    if not memory:
        raise SystemExit("run it as the service of scripts/release_check.py (memory only)")
    fetch(settings, Path(memory))
    return 0 if run(Path(memory), settings, Path.cwd(), passed) else 1


def run(folder: Path, settings: Settings, root: Path, passed: Path) -> bool:
    from smriti_worker.indic_worker import Engines

    engines = Engines(settings)
    engines.load()
    done: dict[str, Any] = {}

    def one(name: str, check: Any) -> None:  # noqa: ANN401
        try:
            done[name] = check()
        except Exception as exc:  # noqa: BLE001 - every recording is tried; any error fails the check
            done[name] = {"problems": [f"{type(exc).__name__}"]}
        print(f"RELEASE CHECK {name} {json.dumps(done[name])}", flush=True)

    recordings = sorted(folder.glob("*/audio.*"), key=lambda p: p.stat().st_size)
    work = folder / "work"
    work.mkdir(mode=0o700, exist_ok=True)
    for wav in sorted(folder.glob("*/window.wav")):
        one(wav.parent.name, lambda wav=wav: check_window(engines, wav))
    for i, audio in enumerate(recordings):
        name = audio.parent.name
        if i == 0:  # the shortest also as a live meeting
            one(f"{name}@live", lambda a=audio: check_recording(engines, a, work, True))
        one(name, lambda a=audio: check_recording(engines, a, work, False))
    shutil.rmtree(work, ignore_errors=True)
    ok = len(recordings) >= MIN_RECORDINGS and not any(d["problems"] for d in done.values())
    passed.unlink(missing_ok=True)
    if ok:
        passed.write_text(json.dumps({"fingerprint": fingerprint(root), "results": done}))
    print(f"RELEASE CHECK {'PASSED' if ok else 'FAILED'} ({len(recordings)} recordings)")
    return ok

"""Run pyannote speaker diarization pipelines on one audio file (plan 10.50), on the
R730 host in its own environment (`~/conversational_intelligence/diar-candidates`).

Numbers only on stdout (one JSON line per model): speakers found, turns, CPU seconds,
real-time factor, peak memory. With --turns-out, the turns (start, end, anonymous
speaker) are written to that file for scoring; never text or audio.

--offline proves the models run with no network: started with HF_HUB_OFFLINE=1 and
no token (checked), and
every outgoing connection refused inside this process (any download attempt fails).

    python pyannote_run.py --audio call.mp3 --cache ./hf [--offline] [--turns-out t.json]
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import sys
import time

MODELS = {
    # model id: pinned revision (Hugging Face commit, read 2026-12-10)
    "pyannote/speaker-diarization-3.1": "84fd259124",
    "pyannote/speaker-diarization-community-1": "3533c8cf8e",
}
SAMPLE_RATE = 16000


def block_network() -> None:
    import socket

    def refuse(*args: object, **kwargs: object) -> None:
        raise OSError("network blocked: offline check")

    socket.socket.connect = refuse  # type: ignore[method-assign]
    socket.create_connection = refuse  # type: ignore[assignment]


def decode(path: str):  # noqa: ANN201
    import av
    import numpy as np
    import torch

    chunks = []
    with av.open(path) as container:
        stream = next(s for s in container.streams if s.type == "audio")
        resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
        for frame in container.decode(stream):
            for res in resampler.resample(frame):
                chunks.append(res.to_ndarray().reshape(-1))
    samples = np.concatenate(chunks).astype("float32")
    return torch.from_numpy(samples).unsqueeze(0)


def full_revision(model: str, short: str, cache: str) -> str:
    """The full commit hash cached for `model` that starts with `short`."""
    folder = os.path.join(cache, "models--" + model.replace("/", "--"), "snapshots")
    if os.path.isdir(folder):
        for name in os.listdir(folder):
            if name.startswith(short):
                return name
    return short


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--audio", required=True)
    ap.add_argument("--cache", required=True)
    ap.add_argument("--model", action="append", choices=sorted(MODELS))
    ap.add_argument("--threads", type=int, default=16)
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--num-speakers", type=int)
    ap.add_argument("--turns-out")
    args = ap.parse_args()
    if args.offline:
        # Started as `env -u HF_TOKEN HF_HUB_OFFLINE=1 python pyannote_run.py --offline`.
        if os.environ.get("HF_HUB_OFFLINE") != "1" or os.environ.get("HF_TOKEN"):
            print("--offline needs HF_HUB_OFFLINE=1 and no HF_TOKEN", file=sys.stderr)
            return 2
        block_network()
    import torch
    from pyannote.audio import Pipeline

    torch.set_num_threads(args.threads)
    waveform = decode(args.audio)
    seconds = waveform.shape[1] / SAMPLE_RATE
    turns_all = {}
    for model in args.model or sorted(MODELS):
        row = {"model": model, "offline": args.offline, "audio_seconds": round(seconds, 1)}
        try:
            started = time.perf_counter()
            revision = MODELS[model]
            if args.offline:
                revision = full_revision(model, revision, args.cache)
            pipe = Pipeline.from_pretrained(
                model,
                revision=revision if args.offline else None,
                token=None if args.offline else os.environ.get("HF_TOKEN"),
                cache_dir=args.cache,
            )
            load = time.perf_counter() - started
            cpu0, t0 = time.process_time(), time.perf_counter()
            kwargs = {"num_speakers": args.num_speakers} if args.num_speakers else {}
            out = pipe({"waveform": waveform, "sample_rate": SAMPLE_RATE}, **kwargs)
            wall = time.perf_counter() - t0
            cpu = time.process_time() - cpu0
            annotation = getattr(out, "speaker_diarization", out)
            turns = [
                (round(seg.start * 1000), round(seg.end * 1000), str(spk))
                for seg, _, spk in annotation.itertracks(yield_label=True)
            ]
            turns_all[model] = turns
            row.update(
                speakers=len({t[2] for t in turns}),
                turns=len(turns),
                load_seconds=round(load, 1),
                wall_seconds=round(wall, 1),
                cpu_seconds=round(cpu, 1),
                rtf=round(wall / seconds, 4) if seconds else None,
                cpu_seconds_per_audio_hour=round(cpu / seconds * 3600, 1) if seconds else None,
                threads=args.threads,
                peak_memory_mb=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
            )
        except Exception as exc:  # noqa: BLE001 - reported by type
            row["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        print(json.dumps(row), flush=True)
    if args.turns_out:
        with open(args.turns_out, "w") as f:
            json.dump(turns_all, f)
    return 0


if __name__ == "__main__":
    sys.exit(main())

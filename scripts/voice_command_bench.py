"""Plan 18.8: which on-prem recognizer for short voice commands, by measurement (R730).

Run in the Indic worker's environment, from its folder, at the lowest priority:
    nice -n 19 .venv/bin/python <bench>/voice_command_bench.py --out <bench>/results.json
(copy this file and backend/src/smriti_backend/voice/intents.py into <bench> first;
`--real` adds the golden-call clips; Hindi commands need voices/hi_IN-pratham-medium.onnx).

Clips:
- real: short lines (1-4.5 s) of the golden phone calls, cut at the times of their
  existing transcript draft (`drafts/sarvam.json`); that draft's text is a stand-in
  reference (agreement, not accuracy: no golden sample is verified yet);
- english_commands: synthetic English commands spoken by Piper's LJSpeech voice (public
  domain), scored on whether the command parser understood them.

Every recognizer runs in its own process (load time, peak memory of its own) with
`--threads` CPU threads. Numbers only in the output: no text of the calls.
"""

from __future__ import annotations

import argparse
import glob
import json
import multiprocessing as mp
import os
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVAL = Path.home() / "conversational_intelligence" / "eval-data" / "asr"
FW_MODELS = Path.home() / "conversational_intelligence" / "asr-bench" / "models"
TTS = HERE / "tts-venv" / "bin" / "piper"
VOICE = HERE / "voices" / "en_US-ljspeech-medium.onnx"
# Piper's Hindi voice (rhasspy/piper-voices, hi_IN pratham medium); Hindi and Hinglish
# commands are spoken by it when present (synthetic only: no real audio).
VOICE_HI = HERE / "voices" / "hi_IN-pratham-medium.onnx"
SR = 16000

# (text, what the app expected, intent the parser should find)
ENGLISH = [
    ("Start recording", "nothing", "start_recording"),
    ("Stop the recording", "nothing", "stop_recording"),
    ("Smriti, stop recording", "recording", "stop_recording"),
    ("Yes", "yes_no", "yes"),
    ("Yes, please", "yes_no", "yes"),
    ("Okay", "yes_no", "yes"),
    ("No", "yes_no", "no"),
    ("No, thanks", "yes_no", "no"),
    ("Cancel", "yes_no", "cancel"),
    ("Can you repeat that", "nothing", "repeat"),
    ("The name is Budget review", "meeting_name", "meeting_name"),
    ("Weekly sync with the sales team", "meeting_name", "meeting_name"),
    ("In the room", "meeting_type", "meeting_type"),
    ("We are all here in the office", "meeting_type", "meeting_type"),
    ("It is an online call", "meeting_type", "meeting_type"),
    ("Online", "meeting_type", "meeting_type"),
    ("Open my action points", "nothing", "assistant"),
    ("Find the budget review meeting", "nothing", "assistant"),
    ("Start recording, we are in the room", "nothing", "start_recording"),
    ("Switch to the dark theme", "nothing", "assistant"),
]

# Hindi (Devanagari) and Hinglish (written as spoken) commands, same parser expectations.
HINDI = [
    ("रिकॉर्डिंग शुरू करो", "nothing", "start_recording"),
    ("रिकॉर्डिंग बंद करो", "nothing", "stop_recording"),
    ("स्मृति, रिकॉर्डिंग बंद करो", "recording", "stop_recording"),
    ("हाँ", "yes_no", "yes"),
    ("हाँ जी, ठीक है", "yes_no", "yes"),
    ("नहीं", "yes_no", "no"),
    ("रहने दो", "yes_no", "cancel"),
    ("फिर से बोलो", "nothing", "repeat"),
    ("कमरे में", "meeting_type", "meeting_type"),
    ("ऑनलाइन मीटिंग है", "meeting_type", "meeting_type"),
    ("बजट मीटिंग", "meeting_name", "meeting_name"),
    ("मेरे एक्शन पॉइंट्स खोलो", "nothing", "assistant"),
    ("recording shuru karo", "nothing", "start_recording"),
    ("recording band karo", "nothing", "stop_recording"),
    ("haan ji", "yes_no", "yes"),
    ("nahi", "yes_no", "no"),
    ("hum room mein hain", "meeting_type", "meeting_type"),
    ("mera voice page khol do", "nothing", "assistant"),
]


def real_clips(per_call: int) -> list[tuple[str, int, int, str]]:
    """(audio file, start ms, end ms, stand-in text) from each call's draft."""
    clips = []
    for sample in sorted(EVAL.glob("*/")):
        draft = sample / "drafts" / "sarvam.json"
        if not draft.exists():
            continue
        lines = json.loads(draft.read_text())["lines"]
        took = 0
        for ln in lines:
            dur = ln["end_ms"] - ln["start_ms"]
            if not 1000 <= dur <= 4500 or not ln["text"].strip():
                continue
            files = glob.glob(str(sample / "audio" / f"{ln['track']}.*"))
            if not files:
                continue
            clips.append((files[0], ln["start_ms"], ln["end_ms"], ln["text"]))
            took += 1
            if took >= per_call:
                break
    return clips


def decode(path: str):  # noqa: ANN201
    import numpy as np

    out = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            path,
            "-ac",
            "1",
            "-ar",
            str(SR),
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(out, dtype=np.int16)


def synth(folder: Path, lines: list, voice: Path, tag: str) -> list[tuple[str, str, str, str]]:
    made = []
    if not voice.exists():
        return made
    for i, (text, expect, intent) in enumerate(lines):
        wav = folder / f"{tag}{i:02d}.wav"
        subprocess.run(
            [str(TTS), "--model", str(voice), "--output_file", str(wav)],
            input=text.encode(),
            capture_output=True,
            check=True,
        )
        made.append((str(wav), text, expect, intent))
    return made


def make(name: str, threads: int):  # noqa: ANN201
    """A function int16 samples -> text, loaded once."""
    if name == "indic_core":
        from smriti_backend.settings import get_settings
        from smriti_worker.candidates.indic import IndicTranscribeTranscriber
        from smriti_worker.loudness import normalize

        settings = get_settings()
        asr = IndicTranscribeTranscriber(settings, "core")
        asr.load()

        def indic(pcm):  # noqa: ANN001, ANN202 - as smriti_worker.voice_commands does
            if settings.indic_worker_loudness_target_dbfs is not None:
                pcm = normalize(
                    pcm,
                    settings.indic_worker_loudness_target_dbfs,
                    settings.indic_worker_max_gain_db,
                )
            return " ".join(s.text for s in asr._decode_piece(pcm, 0, 0))

        return indic
    from faster_whisper import WhisperModel

    repo = {"fw_small": "small", "fw_medium": "medium", "fw_turbo": "large-v3-turbo"}[name]
    model = WhisperModel(
        repo, device="cpu", compute_type="int8", cpu_threads=threads, download_root=str(FW_MODELS)
    )

    def run(pcm):  # noqa: ANN001, ANN202
        segs, _ = model.transcribe(
            pcm.astype("float32") / 32768.0,
            beam_size=1,
            vad_filter=False,
            condition_on_previous_text=False,
            temperature=0.0,
            without_timestamps=True,
            max_new_tokens=64,
        )
        return " ".join(s.text for s in segs)

    return run


def agreement(a: str, b: str) -> float:
    from rapidfuzz.distance import Levenshtein

    from smriti_backend import textnorm

    x, y = textnorm.romanized(a), textnorm.romanized(b)
    if not y:
        return 0.0
    return max(0.0, 1 - Levenshtein.distance(x, y) / len(y))


def commands(run, clips: list) -> tuple[list[float], int]:  # noqa: ANN001
    from intents import Expect, understand

    times, understood = [], 0
    for path, _text, expect, intent in clips:
        pcm = decode(path)
        t = time.monotonic()
        heard = run(pcm)
        times.append(time.monotonic() - t)
        rec = expect == "recording"
        got = understand(heard, Expect(expect if not rec else "nothing"), recording=rec)
        understood += got.intent.value == intent
    return times, understood


def one_model(name: str, threads: int, real: list, english: list, hindi: list, queue) -> None:  # noqa: ANN001
    os.environ["OMP_NUM_THREADS"] = os.environ["MKL_NUM_THREADS"] = str(threads)
    try:
        import torch

        torch.set_num_threads(threads)
    except ImportError:
        pass
    sys.path.insert(0, str(HERE))

    started = time.monotonic()
    run = make(name, threads)
    load_s = time.monotonic() - started
    run(decode(english[0][0])[:SR])  # warm-up, not counted
    real_t, agree, audio_s = [], [], 0.0
    for path, a, b, ref in real:
        pcm = decode_cached(path)[a * SR // 1000 : b * SR // 1000]
        t = time.monotonic()
        text = run(pcm)
        real_t.append(time.monotonic() - t)
        audio_s += len(pcm) / SR
        agree.append(agreement(text, ref))
    eng_t, understood = commands(run, english)
    hi_t, hi_understood = commands(run, hindi)
    q = lambda xs, p: sorted(xs)[min(len(xs) - 1, int(p * len(xs)))]  # noqa: E731
    queue.put(
        {
            "model": name,
            "threads": threads,
            "load_s": round(load_s, 1),
            "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
            "real_clips": len(real_t),
            "real_audio_s": round(audio_s, 1),
            "real_median_s": round(statistics.median(real_t), 2) if real_t else None,
            "real_p90_s": round(q(real_t, 0.9), 2) if real_t else None,
            "real_rtf": round(sum(real_t) / audio_s, 3) if real_t else None,
            "agreement_with_draft": round(statistics.mean(agree), 3) if agree else None,
            "english_commands": len(english),
            "english_understood": understood,
            "english_median_s": round(statistics.median(eng_t), 2),
            "english_p90_s": round(q(eng_t, 0.9), 2),
            "hindi_commands": len(hindi),
            "hindi_understood": hi_understood,
            "hindi_median_s": round(statistics.median(hi_t), 2) if hi_t else None,
            "hindi_p90_s": round(q(hi_t, 0.9), 2) if hi_t else None,
        }
    )


_cache: dict = {}


def decode_cached(path: str):  # noqa: ANN201
    if path not in _cache:
        _cache[path] = decode(path)
    return _cache[path]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--per-call", type=int, default=6)
    ap.add_argument("--models", default="indic_core,fw_small,fw_medium,fw_turbo")
    ap.add_argument("--real", action="store_true", help="also the golden-call clips")
    a = ap.parse_args()
    real = real_clips(a.per_call) if a.real else []
    folder = Path(tempfile.mkdtemp(prefix="voice-cmd-"))
    english = synth(folder, ENGLISH, VOICE, "en")
    hindi = synth(folder, HINDI, VOICE_HI, "hi")
    results = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "load_avg": os.getloadavg(),
        "nproc": os.cpu_count(),
        "models": [],
    }
    ctx = mp.get_context("spawn")
    for name in a.models.split(","):
        q = ctx.Queue()
        p = ctx.Process(target=one_model, args=(name, a.threads, real, english, hindi, q))
        p.start()
        try:
            res = q.get(timeout=7200)
        except Exception as exc:  # noqa: BLE001
            res = {"model": name, "failed": type(exc).__name__}
        p.join(60)
        res["load_avg_after"] = os.getloadavg()[0]
        print(json.dumps(res), flush=True)
        results["models"].append(res)
        a.out.write_text(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

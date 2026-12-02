"""Speech-enhancement trial on the golden calls (plan 10.21), on the R730 host.

For every golden call with a Sarvam draft: diarize once, cut speaker turns as the
Indic worker does (same padding, loudness normalization and model), transcribe them
without and with DeepFilterNet, and compare: agreement with Sarvam's transcript
(1 - word error rate on cross-script keys), the share of words in immediate
repetitions, and words captured. Numbers only (eval/results/enhance/<time>.json).

    python -m smriti_eval enhance-eval          # in the evaluation environment
"""

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from smriti_backend.settings import get_settings
from smriti_eval.golden import GOLDEN_DIR
from smriti_worker.enhance import Enhancer, summary
from smriti_worker.indic_worker import MIN_CUT_MS, Engines, transcribe_cuts
from smriti_worker.turn_cuts import plan_cuts

RESULTS = Path(__file__).resolve().parents[2] / "results" / "enhance"


class _NoStop:
    def check(self) -> None:
        return None


def _reference(draft: Path) -> str:
    data = json.loads(draft.read_text())
    return " ".join(str(line.get("text", "")) for line in data.get("lines") or [])


def _mean(values: list[float | None]) -> float | None:
    known = [v for v in values if v is not None]
    return round(sum(known) / len(known), 4) if known else None


def run(limit: int | None = None) -> Path:
    from smriti_worker.candidates.base import decode_pcm

    settings = get_settings()
    engines = Engines(settings)
    engines.load()
    enhancer = Enhancer()
    s = settings
    pad = s.indic_worker_pad_ms
    max_ms = int(s.indic_worker_max_cut_seconds * 1000) - 2 * pad
    samples: list[dict[str, Any]] = []
    calls = sorted(p for p in GOLDEN_DIR.iterdir() if (p / "drafts" / "sarvam.json").exists())
    for folder in calls[:limit]:
        audio = next((folder / "audio").iterdir())
        with audio.open("rb") as f:
            turns = engines.diarizer.diarize(f)
        with audio.open("rb") as f:
            pcm = decode_pcm(f)
        cuts = [
            c
            for c in plan_cuts(
                turns, pcm, pad_ms=pad, gap_ms=s.indic_worker_merge_gap_ms, max_ms=max_ms
            )
            if c.end_ms - c.start_ms >= MIN_CUT_MS
        ]
        reference = _reference(folder / "drafts" / "sarvam.json")
        started = time.monotonic()
        plain, plain_s = transcribe_cuts(engines, pcm, cuts, _NoStop())  # type: ignore[arg-type]
        clean, clean_s = transcribe_cuts(engines, pcm, cuts, _NoStop(), enhancer)  # type: ignore[arg-type]
        samples.append(
            {
                "sample": folder.name,
                "audio_seconds": round(len(pcm) / 16000, 1),
                "cuts": len(cuts),
                "plain": {**summary(" ".join(plain), reference), "seconds": round(plain_s, 1)},
                "deepfilternet": {
                    **summary(" ".join(clean), reference),
                    "seconds": round(clean_s, 1),
                },
                "total_seconds": round(time.monotonic() - started, 1),
            }
        )
        print(folder.name, samples[-1]["plain"], samples[-1]["deepfilternet"], flush=True)
    totals = {
        variant: {
            "agreement_with_sarvam": _mean([x[variant].get("agreement") for x in samples]),
            "repetition_share": _mean([x[variant]["repetition_share"] for x in samples]),
            "words": sum(x[variant]["words"] for x in samples),
            "seconds": round(sum(x[variant]["seconds"] for x in samples), 1),
        }
        for variant in ("plain", "deepfilternet")
    }
    totals["calls"] = len(samples)  # type: ignore[assignment]
    totals["better_agreement_calls"] = sum(  # type: ignore[assignment]
        (x["deepfilternet"].get("agreement") or 0) > (x["plain"].get("agreement") or 0)
        for x in samples
    )
    RESULTS.mkdir(parents=True, exist_ok=True)
    out = RESULTS / f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-enhance.json"
    out.write_text(json.dumps({"suite": "enhance", "model": engines.asr.model_name,
                               "totals": totals, "samples": samples}, indent=2))  # fmt: skip
    print(json.dumps(totals, indent=2))
    return out

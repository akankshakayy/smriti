"""Whole-track pieces vs per-turn transcription, same recognizer, same samples
(`python -m smriti_eval asr-turns`). Results: results/asr-turns/<time>-<commit>.json."""

import json
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from smriti_backend.settings import Settings
from smriti_eval import turns as turn_cuts
from smriti_eval.asr_eval import RESULTS_DIR, Totals, config_of, git_info, score_track
from smriti_eval.coverage import coverage
from smriti_eval.golden import Sample, check_audio
from smriti_worker.asr import Transcriber
from smriti_worker.diarization import Diarizer, SpeakerTurn

TURN_RESULTS_DIR = RESULTS_DIR.parent / "asr-turns"
SOURCES = ("diarizer", "reference")
COMPARE = [
    "wer", "wer_script_equivalent", "wer_basic", "cpwer", "cpwer_script_equivalent",
    "missed_speech_s", "asr_rtf",
]  # fmt: skip


def reference_turns(sample: Sample, source: str) -> list[SpeakerTurn]:
    labels: dict[str, int] = {}
    return [
        SpeakerTurn(t.start_ms, t.end_ms, labels.setdefault(t.speaker, len(labels)))
        for t in sample.turns
        if t.source == source
    ]


def run(
    samples: Sequence[Sample],
    transcriber: Transcriber,
    diarizer: Diarizer,
    settings: Settings,
    *,
    turn_source: str = "diarizer",
    results_dir: Path = TURN_RESULTS_DIR,
) -> tuple[dict[str, Any], Path]:
    started_at = datetime.now(UTC)
    whole, by_turn = Totals(), Totals()
    per_track: list[dict[str, Any]] = []
    cut_count = padded_ms = 0
    for sample in samples:
        check_audio(sample)
        for track in sample.tracks:
            t0 = time.monotonic()
            with track.audio.open("rb") as audio:
                asr = transcriber.transcribe(audio)
            asr_s = time.monotonic() - t0
            t0 = time.monotonic()
            with track.audio.open("rb") as audio:
                diarized = diarizer.diarize(audio)
            diar_s = time.monotonic() - t0
            w_totals, _ = score_track(sample, track.source, asr, diarized, asr_s, diar_s)
            whole.add(w_totals)

            with track.audio.open("rb") as audio:
                pcm = turn_cuts.decode(audio)
            turns = (
                reference_turns(sample, track.source) if turn_source == "reference" else diarized
            )
            cuts = turn_cuts.plan_cuts(turns, pcm)
            t0 = time.monotonic()
            t_asr, labels = turn_cuts.transcribe_turns(transcriber, pcm, cuts)
            t_totals, _ = score_track(
                sample, track.source, t_asr, labels, time.monotonic() - t0, diar_s
            )
            by_turn.add(t_totals)
            cut_count += len(cuts)
            padded_ms += sum(c.end_ms - c.start_ms for c in cuts)
            per_track.append(
                {
                    "sample": sample.id,
                    "source": track.source,
                    "cuts": len(cuts),
                    "whole": {k: w_totals.summary()[k] for k in COMPARE},
                    "turns": {k: t_totals.summary()[k] for k in COMPARE},
                }
            )
    git = git_info(Path(__file__).resolve().parent)
    result = {
        "suite": "asr-turns",
        "golden_coverage": coverage(),
        "run_at": started_at.isoformat(),
        "git": git,
        "turn_source": turn_source,
        "cuts": {
            "count": cut_count,
            "pad_ms": turn_cuts.PAD_MS,
            "merge_gap_ms": turn_cuts.MERGE_GAP_MS,
            "max_cut_ms": turn_cuts.MAX_CUT_MS,
            "audio_heard_s": round(padded_ms / 1000, 1),
        },
        "config": config_of(settings, transcriber, diarizer),
        "whole": whole.summary(),
        "turns": by_turn.summary(),
        "tracks": per_track,
    }
    results_dir.mkdir(parents=True, exist_ok=True)
    commit = (git["commit"] or "nogit")[:8] + ("-dirty" if git["dirty"] else "")
    path = results_dir / f"{started_at.strftime('%Y%m%dT%H%M%SZ')}-{commit}-{turn_source}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result, path


def format_comparison(result: dict[str, Any]) -> str:
    def cell(value: object) -> str:
        return "-" if value is None else f"{value:.3f}" if isinstance(value, float) else str(value)

    rows = [["metric", "whole-track", f"turns ({result['turn_source']})", "difference"]]
    for key in COMPARE:
        a, b = result["whole"].get(key), result["turns"].get(key)
        diff = round(b - a, 4) if isinstance(a, float) and isinstance(b, float) else None
        rows.append([key, cell(a), cell(b), cell(diff)])
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(v.ljust(w) for v, w in zip(r, widths, strict=True)) for r in rows)

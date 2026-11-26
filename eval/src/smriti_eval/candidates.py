"""Open-source speech-to-text candidates on the golden calls (plan 4.13).

    python -m smriti_eval candidate-drafts --asr-provider tara [--variant turns|pieces]
    python -m smriti_eval diarizer-compare [--sample ...]

candidate-drafts writes each candidate's transcript of every Sahayak golden call into
the call's drafts/ folder (on_prem: true), so it appears on the correction page next
to Sarvam's, Groq's, the live site's and faster-whisper's. Two variants per model:

- pieces: the whole track in fixed pieces of at most CANDIDATE_MAX_WINDOW_SECONDS,
  cut at the quietest moment; one line per piece; its speaker is the diarizer label
  that overlaps it most.
- turns: one decode per speaker turn from our diarizer (sherpa-onnx): same-speaker
  turns less than 1 s apart merged, each cut padded 200 ms (turns.plan_cuts), so the
  model hears one voice at a time, as Indic-Transcribe is trained for.

It also records how heavy each model is on this machine: peak memory, seconds per
call and the real-time factor (results/candidates/, numbers only). An existing
draft is never overwritten, so an interrupted run resumes where it stopped.

diarizer-compare runs Tiron (speaker turns only) and sherpa-onnx on the same calls.
No reference turns are verified yet, so it reports agreement, not accuracy: speakers
found, speech seconds, the diarization error of one against the other, and of each
against the speaker labels in Sarvam's draft (a third opinion, not ground truth).
"""

from __future__ import annotations

import json
import platform
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from smriti_eval import turns as turn_cuts
from smriti_eval.golden import GOLDEN_DIR, META_FILE
from smriti_eval.golden_import import (
    Draft,
    DraftLine,
    GoldenImportError,
    _speaker_of,
    load_draft,
    write_draft,
)
from smriti_eval.metrics import der, total_ms

if TYPE_CHECKING:
    from smriti_backend.settings import Settings
    from smriti_worker.asr import Transcriber
    from smriti_worker.diarization import Diarizer, SpeakerTurn

RESULTS_DIR = Path(__file__).resolve().parents[2] / "results" / "candidates"
SAHAYAK = "sahayak_call"
VARIANTS = ("pieces", "turns")
# Draft names: provider + the output mode the model was run in.
MODE_OF = {
    "tara": "mixedcode",
    "indic_transcribe_core": "native",
    "indic_transcribe_flex": "mixed",
}
SARVAM_DRAFT = "sarvam"


def draft_name(provider: str, variant: str, settings: Settings) -> str:
    mode = MODE_OF.get(provider, "")
    if provider == "indic_transcribe_flex":
        mode = settings.indic_transcribe_flex_mode
    return "_".join(p for p in (provider, mode, variant) if p)


def call_dirs(sample_ids: Sequence[str] = (), root: Path = GOLDEN_DIR) -> list[Path]:
    """The golden samples to draft: the named ones, else every Sahayak call."""
    found = []
    for path in sorted(p for p in root.iterdir() if (p / META_FILE).is_file()):
        meta = json.loads((path / META_FILE).read_text(encoding="utf-8"))
        if sample_ids:
            if path.name in sample_ids:
                found.append(path)
        elif meta.get("source") == SAHAYAK:
            found.append(path)
    missing = set(sample_ids) - {p.name for p in found}
    if missing:
        raise GoldenImportError(f"no such sample: {', '.join(sorted(missing))}")
    return found


def _tracks(sample_dir: Path) -> list[dict[str, Any]]:
    meta = json.loads((sample_dir / META_FILE).read_text(encoding="utf-8"))
    return list(meta["tracks"])


def _has_draft(sample_dir: Path, name: str) -> bool:
    return (sample_dir / "drafts" / f"{name}.json").exists()


@dataclass
class CallStats:
    sample: str
    audio_s: float
    diarize_s: float
    asr_s: dict[str, float]
    lines: dict[str, int]
    resplit_flags: dict[str, int]

    def to_json(self) -> dict[str, Any]:
        rtf = {
            v: round(s / self.audio_s, 3) if self.audio_s else None for v, s in self.asr_s.items()
        }
        return {
            "sample": self.sample,
            "audio_s": round(self.audio_s, 2),
            "diarize_s": round(self.diarize_s, 2),
            "asr_s": {v: round(s, 2) for v, s in self.asr_s.items()},
            "rtf": rtf,
            "lines": self.lines,
            "window_token_limit_reached": self.resplit_flags,
        }


def _lines(source: str, segments: Sequence[Any], turns: Sequence[SpeakerTurn]) -> list[DraftLine]:
    return [
        DraftLine(
            source,
            seg.start_ms,
            seg.end_ms,
            _speaker_of(seg.start_ms, seg.end_ms, turns),
            seg.text.strip(),
        )
        for seg in sorted(segments, key=lambda s: s.start_ms)
        if seg.text.strip()
    ]


def draft_call(
    sample_dir: Path,
    transcriber: Transcriber,
    diarizer: Diarizer,
    settings: Settings,
    variants: Sequence[str] = VARIANTS,
    host: str | None = None,
) -> CallStats | None:
    """Write the call's missing candidate drafts; None if every one already exists."""
    if getattr(transcriber, "is_cloud", False):
        raise GoldenImportError(f"{transcriber.model_name} is a cloud recognizer: on-prem only")
    provider = str(getattr(transcriber, "provider", "faster_whisper"))
    todo = [v for v in variants if not _has_draft(sample_dir, draft_name(provider, v, settings))]
    if not todo:
        return None
    lines: dict[str, list[DraftLine]] = {v: [] for v in todo}
    asr_s = {v: 0.0 for v in todo}
    flags = {v: 0 for v in todo}
    audio_ms = 0
    diarize_s = 0.0
    max_cut_ms = round(settings.candidate_max_window_seconds * 1000) - 2 * turn_cuts.PAD_MS
    for track in _tracks(sample_dir):
        audio = sample_dir / track["audio"]
        with audio.open("rb") as f:
            pcm = turn_cuts.decode(f)
        audio_ms += len(pcm) * 1000 // turn_cuts.SAMPLE_RATE
        t0 = time.monotonic()
        diarized = diarizer.diarize(turn_cuts.wav_bytes(pcm))
        diarize_s += time.monotonic() - t0
        if "pieces" in todo:
            t0 = time.monotonic()
            result = transcriber.transcribe(turn_cuts.wav_bytes(pcm))
            asr_s["pieces"] += time.monotonic() - t0
            lines["pieces"] += _lines(track["source"], result.segments, diarized)
            flags["pieces"] += sum(s.window_token_limit_reached for s in result.segments)
        if "turns" in todo:
            cuts = turn_cuts.plan_cuts(diarized, pcm, max_ms=max_cut_ms)
            t0 = time.monotonic()
            result, labels = turn_cuts.transcribe_turns(transcriber, pcm, cuts)
            asr_s["turns"] += time.monotonic() - t0
            lines["turns"] += _lines(track["source"], result.segments, labels)
            flags["turns"] += sum(s.window_token_limit_reached for s in result.segments)
    where = host or platform.node()
    for variant in todo:
        how = (
            "one decode per speaker turn from the sherpa-onnx diarizer (same-speaker turns "
            f"< {turn_cuts.MERGE_GAP_MS} ms apart merged, cuts padded {turn_cuts.PAD_MS} ms); "
            "the line's speaker is the turn's"
            if variant == "turns"
            else f"fixed pieces of at most {settings.candidate_max_window_seconds:g} s cut at "
            "the quietest moment, one line per piece; speaker = the diarizer label overlapping "
            "it most"
        )
        write_draft(
            sample_dir,
            Draft(
                draft_name(provider, variant, settings),
                provider,
                f"{transcriber.model_name} + {diarizer.model_name}, {variant}",
                True,
                f"{datetime.now(UTC).date().isoformat()}, python -m smriti_eval "
                f"candidate-drafts on {where} (on-prem)",
                f"On-prem: the audio did not leave Eko's machines. {how}. "
                "Speakers are anonymous diarizer labels. Language passed: "
                f"{settings.candidate_language}.",
                lines[variant],
            ),
        )
    return CallStats(
        sample_dir.name,
        audio_ms / 1000,
        diarize_s,
        asr_s,
        {v: len(lines[v]) for v in todo},
        flags,
    )


def summarize_runs(calls: Sequence[CallStats]) -> dict[str, Any]:
    """Totals over the calls drafted in this run."""
    audio = sum(c.audio_s for c in calls)
    variants = sorted({v for c in calls for v in c.asr_s})
    out: dict[str, Any] = {"calls": len(calls), "audio_s": round(audio, 1)}
    for v in variants:
        done = [c for c in calls if v in c.asr_s]
        seconds = sum(c.asr_s[v] for c in done)
        heard = sum(c.audio_s for c in done)
        out[v] = {
            "calls": len(done),
            "asr_s": round(seconds, 1),
            "seconds_per_call": round(seconds / len(done), 1) if done else None,
            "rtf": round(seconds / heard, 3) if heard else None,
        }
    return out


def write_results(kind: str, payload: dict[str, Any], results_dir: Path = RESULTS_DIR) -> Path:
    results_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = results_dir / f"{stamp}-{kind}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return path


# --- diarizer comparison ------------------------------------------------------


def _as_turns(turns: Sequence[SpeakerTurn], prefix: str) -> list[tuple[int, int, str]]:
    return [(t.start_ms, t.end_ms, f"{prefix}{t.speaker}") for t in turns]


def sarvam_turns(sample_dir: Path, source: str) -> list[tuple[int, int, str]] | None:
    """Speaker turns from Sarvam's draft lines (its own labels), or None."""
    path = sample_dir / "drafts" / f"{SARVAM_DRAFT}.json"
    if not path.exists():
        return None
    draft = load_draft(path)
    return [
        (line.start_ms, line.end_ms, f"s:{line.speaker}")
        for line in draft.lines
        if line.track == source and line.end_ms > line.start_ms
    ]


def _rate(
    reference: Sequence[tuple[int, int, str]], hypothesis: Sequence[tuple[int, int, str]]
) -> float | None:
    rate = der(reference, hypothesis).rate
    return round(rate, 3) if rate is not None else None


def compare_call(sample_dir: Path, ours: Diarizer, candidate: Diarizer) -> dict[str, Any]:
    """Agreement between two diarizers on one call (and with Sarvam's labels)."""
    row: dict[str, Any] = {"sample": sample_dir.name, "tracks": []}
    for track in _tracks(sample_dir):
        with (sample_dir / track["audio"]).open("rb") as f:
            pcm = turn_cuts.decode(f)
        timings = {}
        found = {}
        for name, diarizer in (("sherpa_onnx", ours), ("tiron", candidate)):
            t0 = time.monotonic()
            found[name] = diarizer.diarize(turn_cuts.wav_bytes(pcm))
            timings[name] = round(time.monotonic() - t0, 2)
        a, b = _as_turns(found["sherpa_onnx"], "a:"), _as_turns(found["tiron"], "b:")
        sarvam = sarvam_turns(sample_dir, track["source"])
        row["tracks"].append(
            {
                "source": track["source"],
                "audio_s": round(len(pcm) / turn_cuts.SAMPLE_RATE, 2),
                "seconds": timings,
                "speakers": {n: len({t.speaker for t in found[n]}) for n in found},
                "speech_s": {
                    n: round(total_ms([(t.start_ms, t.end_ms) for t in found[n]]) / 1000, 1)
                    for n in found
                },
                "der_tiron_vs_sherpa": _rate(a, b),
                "der_vs_sarvam_labels": (
                    {"sherpa_onnx": _rate(sarvam, a), "tiron": _rate(sarvam, b)} if sarvam else None
                ),
                "sarvam_speakers": len({t[2] for t in sarvam}) if sarvam else None,
                "turns": {n: [[t.start_ms, t.end_ms, t.speaker] for t in found[n]] for n in found},
            }
        )
    return row

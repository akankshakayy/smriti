"""Run the transcription golden set (`make eval`).

Each sample's tracks go through the pipeline's own speech recognition and
diarization (`Transcriber`, `Diarizer`, configured by the same ASR_* and
DIARIZATION_* settings as the worker), and are scored against the references:
WER, CER, missed speech, DER and real-time factor (see `metrics`). Results are
written to eval/results/asr/<UTC time>-<commit>.json with the configuration and
git commit they came from, so runs can be compared.
"""

import json
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from smriti_backend.settings import Settings
from smriti_eval import metrics
from smriti_eval.golden import Sample, check_audio
from smriti_worker.asr import AsrResult, Transcriber
from smriti_worker.diarization import Diarizer, SpeakerTurn

RESULTS_DIR = Path(__file__).resolve().parents[2] / "results" / "asr"
LEVELS = ("romanized", "basic")


@dataclass
class Totals:
    """Sums over tracks/samples, so rates are weighted by length (micro-average)."""

    word_errors: dict[str, int] = field(default_factory=lambda: dict.fromkeys(LEVELS, 0))
    words: dict[str, int] = field(default_factory=lambda: dict.fromkeys(LEVELS, 0))
    char_errors: dict[str, int] = field(default_factory=lambda: dict.fromkeys(LEVELS, 0))
    chars: dict[str, int] = field(default_factory=lambda: dict.fromkeys(LEVELS, 0))
    missed_ms: int = 0
    reference_speech_ms: int = 0
    der_errors_ms: int = 0
    der_reference_ms: int = 0
    audio_ms: int = 0
    asr_seconds: float = 0.0
    diarization_seconds: float = 0.0

    def add(self, other: "Totals") -> None:
        for level in LEVELS:
            self.word_errors[level] += other.word_errors[level]
            self.words[level] += other.words[level]
            self.char_errors[level] += other.char_errors[level]
            self.chars[level] += other.chars[level]
        for name in (
            "missed_ms", "reference_speech_ms", "der_errors_ms", "der_reference_ms",
            "audio_ms", "asr_seconds", "diarization_seconds",
        ):  # fmt: skip
            setattr(self, name, getattr(self, name) + getattr(other, name))

    def summary(self) -> dict[str, Any]:
        def rate(errors: float, total: float) -> float | None:
            return round(errors / total, 4) if total else None

        audio_s = self.audio_ms / 1000
        return {
            "wer": rate(self.word_errors["romanized"], self.words["romanized"]),
            "cer": rate(self.char_errors["romanized"], self.chars["romanized"]),
            "wer_basic": rate(self.word_errors["basic"], self.words["basic"]),
            "cer_basic": rate(self.char_errors["basic"], self.chars["basic"]),
            "missed_speech_s": round(self.missed_ms / 1000, 2),
            "missed_speech_ratio": rate(self.missed_ms, self.reference_speech_ms),
            "der": rate(self.der_errors_ms, self.der_reference_ms),
            "asr_rtf": rate(self.asr_seconds, audio_s),
            "diarization_rtf": rate(self.diarization_seconds, audio_s),
            "audio_s": round(audio_s, 1),
            "reference_words": self.words["romanized"],
        }


def score_track(
    sample: Sample,
    source: str,
    asr: AsrResult,
    turns: Sequence[SpeakerTurn],
    asr_seconds: float,
    diarization_seconds: float,
) -> tuple[Totals, dict[str, Any]]:
    """Scores of one track's pipeline output against the sample's references."""
    totals = Totals(asr_seconds=asr_seconds, diarization_seconds=diarization_seconds)
    totals.audio_ms = asr.duration_ms
    reference = sample.text(source)
    hypothesis = " ".join(s.text for s in sorted(asr.segments, key=lambda s: s.start_ms))
    for level in LEVELS:
        w = metrics.wer(reference, hypothesis, level)
        c = metrics.cer(reference, hypothesis, level)
        totals.word_errors[level], totals.words[level] = w.errors, w.reference_length
        totals.char_errors[level], totals.chars[level] = c.errors, c.reference_length

    ref_turns = [(t.start_ms, t.end_ms, t.speaker) for t in sample.turns if t.source == source]
    # Speech regions: the reference turns, or the transcript lines if there are none.
    speech = [(s, e) for s, e, _ in ref_turns] or [
        (line.start_ms, line.end_ms) for line in sample.lines if line.source == source and line.text
    ]
    totals.reference_speech_ms = metrics.total_ms(speech)
    totals.missed_ms = metrics.missed_ms(speech, [(s.start_ms, s.end_ms) for s in asr.segments])
    if ref_turns:
        error = metrics.der(ref_turns, [(t.start_ms, t.end_ms, str(t.speaker)) for t in turns])
        totals.der_reference_ms = error.reference_ms
        totals.der_errors_ms = error.missed_ms + error.false_alarm_ms + error.confusion_ms
    detail = {
        "source": source,
        **totals.summary(),
        "asr_language": asr.language,
        "hypothesis_speakers": len({t.speaker for t in turns}),
        "reference_speakers": len({t[2] for t in ref_turns}),
        "segments": len(asr.segments),
        "repaired_characters": sum(s.replacement_chars_removed for s in asr.segments),
        "hypothesis": hypothesis,
    }
    return totals, detail


def run_sample(
    sample: Sample, transcriber: Transcriber, diarizer: Diarizer
) -> tuple[Totals, dict[str, Any]]:
    check_audio(sample)
    totals = Totals()
    tracks = []
    for track in sample.tracks:
        started = time.monotonic()
        with track.audio.open("rb") as audio:
            asr = transcriber.transcribe(audio)
        asr_seconds = time.monotonic() - started
        started = time.monotonic()
        with track.audio.open("rb") as audio:
            turns = diarizer.diarize(audio)
        diarization_seconds = time.monotonic() - started
        track_totals, detail = score_track(
            sample, track.source, asr, turns, asr_seconds, diarization_seconds
        )
        totals.add(track_totals)
        tracks.append(detail)
    return totals, {
        "id": sample.id,
        "language": sample.language,
        "reference_status": sample.status,
        **totals.summary(),
        "tracks": tracks,
    }


def git_info(cwd: Path) -> dict[str, Any]:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, check=False
        ).stdout.strip()

    return {
        "commit": git("rev-parse", "HEAD") or None,
        "branch": git("rev-parse", "--abbrev-ref", "HEAD") or None,
        "dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
    }


def config_of(settings: Settings, transcriber: Transcriber, diarizer: Diarizer) -> dict[str, Any]:
    return {
        "asr_provider": str(getattr(transcriber, "provider", "faster_whisper")),
        "transcriber": transcriber.model_name,
        "diarizer": diarizer.model_name,
        **{
            name: str(value)
            for name, value in settings.model_dump().items()
            if name.startswith(("asr_", "diarization_", "sarvam_")) and name != "sarvam_api_key"
        },
    }


def run(
    samples: Sequence[Sample],
    transcriber: Transcriber,
    diarizer: Diarizer,
    settings: Settings,
    *,
    results_dir: Path = RESULTS_DIR,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[dict[str, Any], Path]:
    """Score every sample; write and return the results."""
    started = now()
    totals = Totals()
    per_sample = []
    for sample in samples:
        sample_totals, detail = run_sample(sample, transcriber, diarizer)
        totals.add(sample_totals)
        per_sample.append(detail)
    git = git_info(Path(__file__).resolve().parent)
    result = {
        "suite": "asr",
        "run_at": started.isoformat(),
        "git": git,
        "config": config_of(settings, transcriber, diarizer),
        "totals": totals.summary(),
        "samples": per_sample,
    }
    results_dir.mkdir(parents=True, exist_ok=True)
    commit = (git["commit"] or "nogit")[:8] + ("-dirty" if git["dirty"] else "")
    provider = str(getattr(transcriber, "provider", "faster_whisper"))
    suffix = "" if provider == "faster_whisper" else f"-{provider}"
    path = results_dir / f"{started.strftime('%Y%m%dT%H%M%SZ')}-{commit}{suffix}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result, path


COMPARE = ["wer", "cer", "wer_basic", "missed_speech_s", "der", "asr_rtf"]


def format_comparison(results: dict[str, dict[str, Any]]) -> str:
    """Totals side by side, one row per ASR provider (same verified samples only
    when they were scored on the same samples; the sample count is shown)."""

    def cell(value: object) -> str:
        return "-" if value is None else f"{value:.3f}" if isinstance(value, float) else str(value)

    rows = [["provider", "samples", *COMPARE]]
    rows += [
        [name, str(len(r["samples"])), *(cell(r["totals"].get(c)) for c in COMPARE)]
        for name, r in results.items()
    ]
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(v.ljust(w) for v, w in zip(r, widths, strict=True)) for r in rows)


def format_table(result: dict[str, Any]) -> str:
    columns = ["wer", "cer", "wer_basic", "missed_speech_s", "der", "asr_rtf", "diarization_rtf"]

    def cell(value: object) -> str:
        return "-" if value is None else f"{value:.3f}" if isinstance(value, float) else str(value)

    rows = [["sample", "status", *columns]]
    rows += [
        [s["id"], s["reference_status"], *(cell(s[c]) for c in columns)] for s in result["samples"]
    ]
    rows.append(["TOTAL", "", *(cell(result["totals"][c]) for c in columns)])
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(v.ljust(w) for v, w in zip(r, widths, strict=True)) for r in rows)

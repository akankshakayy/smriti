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
from smriti_eval import breakdown, metrics
from smriti_eval.coverage import coverage
from smriti_eval.golden import Sample, check_audio
from smriti_eval.normalize import UNCLEAR, scored, words
from smriti_worker.asr import AsrResult, Transcriber
from smriti_worker.diarization import Diarizer, SpeakerTurn

RESULTS_DIR = Path(__file__).resolve().parents[2] / "results" / "asr"
LEVELS = ("romanized", "basic", "script_equivalent")
# Suffix of each level's keys in the results ("wer", "wer_basic", ...).
SUFFIX = {"romanized": "", "basic": "_basic", "script_equivalent": "_script_equivalent"}
# Languages the golden set is meant to cover. One with no verified reference words
# is reported as "not measured" rather than left out, so a missing language shows
# (Bengali has no golden samples yet).
EXPECTED_LANGUAGES = ("hi", "hinglish", "en", "bn")
NOT_MEASURED = "not measured"


def _zero() -> dict[str, int]:
    return dict.fromkeys(LEVELS, 0)


@dataclass
class Counts:
    """Errors and reference length per normalization level."""

    errors: dict[str, int] = field(default_factory=_zero)
    length: dict[str, int] = field(default_factory=_zero)

    def add(self, other: "Counts") -> None:
        for level in LEVELS:
            self.errors[level] += other.errors[level]
            self.length[level] += other.length[level]

    def rates(self, prefix: str) -> dict[str, float | None]:
        return {
            f"{prefix}{SUFFIX[level]}": _rate(self.errors[level], self.length[level])
            for level in LEVELS
        }


def _rate(errors: float, total: float) -> float | None:
    return round(errors / total, 4) if total else None


@dataclass
class Totals:
    """Sums over tracks/samples, so rates are weighted by length (micro-average)."""

    words: Counts = field(default_factory=Counts)
    chars: Counts = field(default_factory=Counts)
    # Speaker-attributed (cpWER); only where the reference has turns.
    cp: Counts = field(default_factory=Counts)
    # Word errors per category: language:<x>, meeting_type:<x>, source:<x>, tag:<x>,
    # overlap / no_overlap, short_turn / long_turn.
    categories: dict[str, Counts] = field(default_factory=dict)
    missed_ms: int = 0
    reference_speech_ms: int = 0
    der_errors_ms: int = 0
    der_reference_ms: int = 0
    audio_ms: int = 0
    asr_seconds: float = 0.0
    diarization_seconds: float = 0.0
    # [unclear] in references (CONVENTIONS.md), at the headline (romanized) level:
    # spans, and the hypothesis words they took, both left out of WER and CER.
    unclear_spans: int = 0
    unclear_excluded_words: int = 0

    def category(self, name: str) -> Counts:
        return self.categories.setdefault(name, Counts())

    def add(self, other: "Totals") -> None:
        self.words.add(other.words)
        self.chars.add(other.chars)
        self.cp.add(other.cp)
        for name, counts in other.categories.items():
            self.category(name).add(counts)
        for name in (
            "missed_ms", "reference_speech_ms", "der_errors_ms", "der_reference_ms",
            "audio_ms", "asr_seconds", "diarization_seconds", "unclear_spans",
            "unclear_excluded_words",
        ):  # fmt: skip
            setattr(self, name, getattr(self, name) + getattr(other, name))

    def summary(self) -> dict[str, Any]:
        audio_s = self.audio_ms / 1000
        return {
            **self.words.rates("wer"),
            **self.chars.rates("cer"),
            **self.cp.rates("cpwer"),
            "missed_speech_s": round(self.missed_ms / 1000, 2),
            "missed_speech_ratio": _rate(self.missed_ms, self.reference_speech_ms),
            "der": _rate(self.der_errors_ms, self.der_reference_ms),
            "asr_rtf": _rate(self.asr_seconds, audio_s),
            "diarization_rtf": _rate(self.diarization_seconds, audio_s),
            "audio_s": round(audio_s, 1),
            "reference_words": self.words.length["romanized"],
            "unclear_spans": self.unclear_spans,
            "unclear_excluded_words": self.unclear_excluded_words,
            "breakdown": self.breakdown(),
        }

    def breakdown(self) -> dict[str, dict[str, Any]]:
        rows: dict[str, dict[str, Any]] = {
            name: {**counts.rates("wer"), "reference_words": counts.length["romanized"]}
            for name, counts in self.categories.items()
            if counts.length["romanized"]
        }
        for language in EXPECTED_LANGUAGES:
            rows.setdefault(f"language:{language}", {"status": NOT_MEASURED, "reference_words": 0})
        return dict(sorted(rows.items()))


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
    lines = [line for line in sample.lines if line.source == source]
    hypothesis = " ".join(s.text for s in sorted(asr.segments, key=lambda s: s.start_ms))
    categories = [breakdown.line_categories(sample, line) for line in lines]
    track_categories = [
        f"language:{sample.language}",
        f"meeting_type:{sample.meeting_type}",
        f"source:{sample.origin}",
        *(f"tag:{tag}" for tag in sample.tags),
    ]
    ref_speakers = [breakdown.reference_speaker(line, sample.turns) for line in lines]
    hyp_by_speaker = breakdown.hypothesis_by_speaker(source, asr.segments, turns)
    has_turns = any(t.source == source for t in sample.turns)
    for level in LEVELS:
        ref_words: list[str] = []
        owner: list[int] = []
        for i, line in enumerate(lines):
            tokens = words(line.text, level)
            ref_words += tokens
            owner += [i] * len(tokens)
        hyp_words = words(hypothesis, level)
        alignment = metrics.align(ref_words, hyp_words)
        charged = alignment.charged
        errors = alignment.errors
        length = len(scored(ref_words))
        totals.words.errors[level], totals.words.length[level] = errors, length
        if level == "romanized":
            totals.unclear_spans = alignment.unclear_spans
            totals.unclear_excluded_words = alignment.excluded
        c = metrics.cer(sample.text(source), hypothesis, level)
        totals.chars.errors[level], totals.chars.length[level] = c.errors, c.reference_length
        for name in track_categories:
            totals.category(name).errors[level] += errors
            totals.category(name).length[level] += length
        for word, word_errors, i in zip(ref_words, charged, owner, strict=True):
            if word == UNCLEAR:
                continue
            for name in categories[i]:
                totals.category(name).errors[level] += word_errors
                totals.category(name).length[level] += 1
        if has_turns:
            ref_by_speaker: dict[str, list[str]] = {}
            for line, speaker in zip(lines, ref_speakers, strict=True):
                ref_by_speaker.setdefault(speaker, []).extend(words(line.text, level))
            cp = metrics.cp_wer(
                ref_by_speaker, {k: words(v, level) for k, v in hyp_by_speaker.items()}
            )
            totals.cp.errors[level], totals.cp.length[level] = cp.errors, cp.reference_length

    ref_turns = [(t.start_ms, t.end_ms, t.speaker) for t in sample.turns if t.source == source]
    # Speech regions: the reference turns, or the transcript lines if there are none.
    speech = [(s, e) for s, e, _ in ref_turns] or [
        (line.start_ms, line.end_ms) for line in lines if line.text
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


# A derived version of a recognizer's output (e.g. glossary + script normalization),
# scored next to the output itself.
Normalizer = Callable[[AsrResult], AsrResult]


def run_sample(
    sample: Sample,
    transcriber: Transcriber,
    diarizer: Diarizer,
    normalizer: Normalizer | None = None,
) -> tuple[Totals, dict[str, Any], Totals | None]:
    check_audio(sample)
    totals = Totals()
    normalized = Totals() if normalizer else None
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
        if normalizer and normalized is not None:
            norm_totals, norm_detail = score_track(
                sample, track.source, normalizer(asr), turns, asr_seconds, diarization_seconds
            )
            normalized.add(norm_totals)
            detail["normalized"] = {k: v for k, v in norm_detail.items() if k != "source"}
        tracks.append(detail)
    result = {
        "id": sample.id,
        "language": sample.language,
        "meeting_type": sample.meeting_type,
        "reference_status": sample.status,
        # The meeting the sample was drafted from, so its scores show on that meeting's
        # metrics (plan 16.7); None for phone calls.
        "conversation_id": sample.conversation_id,
        **totals.summary(),
        "tracks": tracks,
    }
    if normalized is not None:
        result["normalized"] = normalized.summary()
    return totals, result, normalized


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
    normalizer: Normalizer | None = None,
    results_dir: Path = RESULTS_DIR,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[dict[str, Any], Path]:
    """Score every sample; write and return the results."""
    started = now()
    totals = Totals()
    normalized = Totals() if normalizer else None
    per_sample = []
    for sample in samples:
        sample_totals, detail, sample_normalized = run_sample(
            sample, transcriber, diarizer, normalizer
        )
        totals.add(sample_totals)
        if normalized is not None and sample_normalized is not None:
            normalized.add(sample_normalized)
        per_sample.append(detail)
    git = git_info(Path(__file__).resolve().parent)
    result = {
        "suite": "asr",
        "golden_coverage": coverage(),
        "run_at": started.isoformat(),
        "git": git,
        "config": config_of(settings, transcriber, diarizer),
        "totals": totals.summary(),
        "samples": per_sample,
    }
    if normalized is not None:
        result["normalized_totals"] = normalized.summary()
    results_dir.mkdir(parents=True, exist_ok=True)
    commit = (git["commit"] or "nogit")[:8] + ("-dirty" if git["dirty"] else "")
    provider = str(getattr(transcriber, "provider", "faster_whisper"))
    suffix = "" if provider == "faster_whisper" else f"-{provider}"
    path = results_dir / f"{started.strftime('%Y%m%dT%H%M%SZ')}-{commit}{suffix}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result, path


COMPARE = [
    "wer", "wer_script_equivalent", "wer_basic", "cpwer", "cer",
    "missed_speech_s", "der", "asr_rtf",
]  # fmt: skip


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
    columns = [
        "wer", "wer_script_equivalent", "wer_basic", "cpwer", "cer", "missed_speech_s", "der",
        "asr_rtf", "diarization_rtf",
    ]  # fmt: skip

    def cell(value: object) -> str:
        return "-" if value is None else f"{value:.3f}" if isinstance(value, float) else str(value)

    rows = [["sample", "status", *columns]]
    rows += [
        [s["id"], s["reference_status"], *(cell(s[c]) for c in columns)] for s in result["samples"]
    ]
    rows.append(["TOTAL", "", *(cell(result["totals"][c]) for c in columns)])
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(v.ljust(w) for v, w in zip(r, widths, strict=True)) for r in rows)


def format_unclear(totals: dict[str, Any]) -> str:
    """How much [unclear] left out of WER and CER (CONVENTIONS.md)."""
    return (
        f"[unclear]: {totals['unclear_spans']} span(s) in the references; "
        f"{totals['unclear_excluded_words']} hypothesis word(s) aligned to them "
        "left out of WER and CER"
    )


def format_breakdown(summary: dict[str, Any]) -> str:
    """WER per category (language, meeting type, overlap, short turns)."""
    columns = ["wer", "wer_script_equivalent", "wer_basic", "reference_words"]

    def cell(value: object) -> str:
        return "-" if value is None else f"{value:.3f}" if isinstance(value, float) else str(value)

    rows = [["category", *columns]]
    for name, v in summary["breakdown"].items():
        if v.get("status") == NOT_MEASURED:
            rows.append([name, NOT_MEASURED, "", "", "0"])
        else:
            rows.append([name, *(cell(v.get(c)) for c in columns)])
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(v.ljust(w) for v, w in zip(r, widths, strict=True)) for r in rows)

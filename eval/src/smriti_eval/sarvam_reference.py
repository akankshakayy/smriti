"""Sarvam as the reference (plan 10.27): `python -m smriti_eval sarvam-reference`
(`make eval-sarvam`).

While most golden calls have no verified reference yet, every system's draft is
scored against Sarvam's draft of the same call: WER and CER at the script-folded
level, words, and immediate repetitions. These numbers are **agreement with Sarvam,
not accuracy**: Sarvam makes mistakes too, so a system that agrees less is not
necessarily worse. Results: eval/results/sarvam-reference/<UTC time>-<commit>.json.

To find out who is right, the passages where Indic-Transcribe (the deployed
configuration) and Sarvam disagree most are written to each sample's
`disagreements.json` (golden data, never committed), with their times; the
correction page lists them to listen to and mark which one is right. A verdict
already given is kept when the passages are computed again.
"""

import json
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from smriti_eval.golden import GOLDEN_DIR, META_FILE
from smriti_eval.golden_import import DraftLine, load_draft
from smriti_eval.metrics import cer, wer

LABEL = "agreement with Sarvam, not accuracy"
REFERENCE = "sarvam"
# The deployed Indic-Transcribe: core model, float32, one cut per speaker turn.
INDIC = "indic_transcribe_core_native_turns"
LEVEL = "romanized"
WINDOW_MS = 10_000
MIN_WORDS = 4
TOP = 10
DISAGREEMENTS_FILE = "disagreements.json"
VERDICTS = ("indic", "sarvam", "both_wrong", "both_right")
RESULTS_DIR = Path(__file__).resolve().parents[2] / "results" / "sarvam-reference"


def sample_dirs(sample_ids: Sequence[str] = (), root: Path = GOLDEN_DIR) -> list[Path]:
    """Samples with a Sarvam draft (the named ones, else all)."""
    out = []
    for path in sorted(p for p in root.iterdir() if (p / META_FILE).exists()):
        if sample_ids and path.name not in sample_ids:
            continue
        if (path / "drafts" / f"{REFERENCE}.json").exists():
            out.append(path)
    return out


def _text(lines: Sequence[DraftLine]) -> str:
    return " ".join(line.text for line in sorted(lines, key=lambda x: (x.start_ms, x.track)))


def repeats(text: str) -> int:
    """Immediate word repeats ("मेल मेल"): a decoder caught in a loop."""
    words = text.split()
    return sum(a == b for a, b in zip(words, words[1:], strict=False))


def score(sample_paths: Sequence[Path]) -> dict[str, Any]:
    """Every system's agreement with Sarvam, per call and pooled."""
    pooled: dict[str, dict[str, int]] = {}
    rows: list[dict[str, Any]] = []
    for sample in sample_paths:
        reference = _text(load_draft(sample / "drafts" / f"{REFERENCE}.json").lines)
        for path in sorted((sample / "drafts").glob("*.json")):
            name = path.stem
            if name == REFERENCE:
                continue
            draft = load_draft(path)
            hyp = _text(draft.lines)
            w, c = wer(reference, hyp, LEVEL), cer(reference, hyp, LEVEL)
            total = pooled.setdefault(
                name,
                {"calls": 0, "word_errors": 0, "words": 0, "char_errors": 0, "chars": 0,
                 "repeats": 0, "hyp_words": 0},
            )  # fmt: skip
            total["calls"] += 1
            total["word_errors"] += w.errors
            total["words"] += w.reference_length
            total["char_errors"] += c.errors
            total["chars"] += c.reference_length
            total["repeats"] += repeats(hyp)
            total["hyp_words"] += len(hyp.split())
            rows.append(
                {
                    "id": f"{sample.name}:{name}",
                    "sample": sample.name,
                    "system": name,
                    "on_prem": draft.on_prem,
                    "wer_vs_sarvam": _rate(w.errors, w.reference_length),
                    "cer_vs_sarvam": _rate(c.errors, c.reference_length),
                    "words": len(hyp.split()),
                    "sarvam_words": len(reference.split()),
                    "repeats": repeats(hyp),
                }
            )
    systems = {
        name: {
            "calls": t["calls"],
            "wer_vs_sarvam": _rate(t["word_errors"], t["words"]),
            "cer_vs_sarvam": _rate(t["char_errors"], t["chars"]),
            "words": t["hyp_words"],
            "sarvam_words": t["words"],
            "repeats": t["repeats"],
        }
        for name, t in sorted(pooled.items(), key=lambda kv: _pooled_wer(kv[1]))
    }
    return {"label": LABEL, "reference": REFERENCE, "level": LEVEL, "calls": len(sample_paths),
            "systems": systems, "samples": rows}  # fmt: skip


def _pooled_wer(total: dict[str, int]) -> float:
    rate = _rate(total["word_errors"], total["words"])
    return 9.0 if rate is None else rate


def _rate(errors: int, n: int) -> float | None:
    return round(errors / n, 4) if n else None


@dataclass(frozen=True)
class Passage:
    track: str
    start_ms: int
    end_ms: int
    sarvam: str
    indic: str
    # Character disagreement: edits / the longer text's characters (0..1).
    disagreement: float

    @property
    def id(self) -> str:
        return f"{self.track}-{self.start_ms}-{self.end_ms}"


def _in_window(lines: Sequence[DraftLine], track: str, start: int, end: int) -> str:
    """The lines whose middle falls in [start, end)."""
    return _text(
        [x for x in lines if x.track == track and start <= (x.start_ms + x.end_ms) // 2 < end]
    )


def passages(
    sarvam: Sequence[DraftLine],
    indic: Sequence[DraftLine],
    window_ms: int = WINDOW_MS,
    top: int = TOP,
) -> list[Passage]:
    """The windows where the two disagree most (at least MIN_WORDS words in one of
    them), most disagreement first, then in time order among equals."""
    found = []
    for track in sorted({x.track for x in [*sarvam, *indic]}):
        end = max((x.end_ms for x in [*sarvam, *indic] if x.track == track), default=0)
        for start in range(0, end, window_ms):
            a = _in_window(sarvam, track, start, start + window_ms)
            b = _in_window(indic, track, start, start + window_ms)
            if max(len(a.split()), len(b.split())) < MIN_WORDS:
                continue
            c = cer(a, b, LEVEL)
            longest = max(c.reference_length, len("".join(b.split())), 1)
            share = round(min(1.0, c.errors / longest), 4)
            found.append(Passage(track, start, start + window_ms, a, b, share))
    found.sort(key=lambda p: (-p.disagreement, p.track, p.start_ms))
    return found[:top]


def write_disagreements(sample: Path, found: Sequence[Passage], at: datetime) -> dict[str, Any]:
    """disagreements.json of one sample; verdicts already given are kept."""
    path = sample / DISAGREEMENTS_FILE
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    verdicts = {p["id"]: p for p in old.get("passages", []) if p.get("verdict")}
    data = {
        "label": LABEL,
        "indic": INDIC,
        "reference": REFERENCE,
        "computed_at": at.isoformat(),
        "passages": [
            {
                "id": p.id,
                "track": p.track,
                "start_ms": p.start_ms,
                "end_ms": p.end_ms,
                "disagreement": p.disagreement,
                "sarvam": p.sarvam,
                "indic": p.indic,
                **{
                    k: verdicts[p.id][k]
                    for k in ("verdict", "judged_by", "judged_at")
                    if p.id in verdicts and k in verdicts[p.id]
                },
            }
            for p in found
        ],
    }
    # Judged passages that are no longer among the top ones stay, at the end.
    shown = {p.id for p in found}
    data["passages"] += [v for k, v in verdicts.items() if k not in shown]
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


def judge(sample: Path, passage_id: str, verdict: str, by: str, at: datetime) -> dict[str, Any]:
    """Record which one is right for a passage (the correction page)."""
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {', '.join(VERDICTS)}")
    path = sample / DISAGREEMENTS_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    for p in data["passages"]:
        if p["id"] == passage_id:
            p["verdict"], p["judged_by"], p["judged_at"] = verdict, by, at.isoformat()
            path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            return p
    raise KeyError(passage_id)


def verdict_counts(sample_paths: Sequence[Path]) -> dict[str, int]:
    counts = dict.fromkeys(VERDICTS, 0)
    counts["open"] = 0
    for sample in sample_paths:
        path = sample / DISAGREEMENTS_FILE
        if not path.exists():
            continue
        for p in json.loads(path.read_text(encoding="utf-8"))["passages"]:
            counts[p.get("verdict") or "open"] += 1
    return counts


def run(
    sample_ids: Sequence[str] = (),
    root: Path = GOLDEN_DIR,
    results_dir: Path = RESULTS_DIR,
    now: datetime | None = None,
) -> Path:
    now = now or datetime.now(UTC)
    samples = sample_dirs(sample_ids, root)
    result = score(samples)
    listed = 0
    for sample in samples:
        indic = sample / "drafts" / f"{INDIC}.json"
        if not indic.exists():
            continue
        found = passages(
            load_draft(sample / "drafts" / f"{REFERENCE}.json").lines, load_draft(indic).lines
        )
        write_disagreements(sample, found, now)
        listed += len(found)
    result["disagreement_passages"] = {
        "system": INDIC,
        "listed": listed,
        "window_ms": WINDOW_MS,
        "per_call": TOP,
        # What people decided on the correction page so far.
        "verdicts": verdict_counts(samples),
    }
    commit, dirty = _git()
    result = {
        "suite": "sarvam-reference",
        "run_at": now.isoformat(),
        "git": {"commit": commit, "dirty": dirty},
        "config": {"provider": REFERENCE},
        # Numbers per system, for the performance dashboard (eval_runs).
        "totals": result["systems"],
        **result,
    }
    results_dir.mkdir(parents=True, exist_ok=True)
    path = results_dir / f"{now.strftime('%Y%m%dT%H%M%SZ')}-{commit}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def _git() -> tuple[str, bool]:
    try:
        head = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        dirty = bool(
            subprocess.run(
                ["git", "status", "--porcelain"], capture_output=True, text=True, check=True
            ).stdout.strip()
        )
        return head or "unknown", dirty
    except (OSError, subprocess.CalledProcessError):
        return "unknown", False


def print_table(result: dict[str, Any]) -> None:
    print(f"{result['label'].upper()} — {result['calls']} calls, script-folded")
    print(f"{'system':<52} {'WER':>7} {'CER':>7} {'words':>7} {'repeats':>8}")
    for name, s in result["systems"].items():
        w = "-" if s["wer_vs_sarvam"] is None else f"{s['wer_vs_sarvam']:.3f}"
        c = "-" if s["cer_vs_sarvam"] is None else f"{s['cer_vs_sarvam']:.3f}"
        print(f"{name:<52} {w:>7} {c:>7} {s['words']:>7} {s['repeats']:>8}")
    print(f"Sarvam: {next(iter(result['systems'].values()), {}).get('sarvam_words', 0)} words")

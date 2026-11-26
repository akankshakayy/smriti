"""How much each draft transcript of the golden calls contains: COVERAGE, NOT ACCURACY.

    python -m smriti_eval draft-coverage [--sample ...] [--json]

Per call and in total, for every draft (Sarvam, Groq Whisper, the live Sahayak site,
faster-whisper and the on-prem candidates): lines, words (whitespace-separated) and
speech seconds (the union of its lines' time spans, per track). A draft with more
words or seconds is not a better draft: it may hear speech the others missed, or
repeat, hallucinate or keep silence. Accuracy needs the typed references (4.2).
Counts only: no transcript text is printed or stored.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from smriti_eval.golden import GOLDEN_DIR, META_FILE
from smriti_eval.golden_import import load_draft
from smriti_eval.metrics import total_ms

LABEL = "coverage, not accuracy"
# Short column names for the drafts the calls were imported with.
SHORT_NAMES = {
    "sarvam": "sarvam",
    "groq_whisper_local_voices": "groq whisper",
    "sahayak_live": "live site",
    "faster_whisper_large-v3-turbo": "faster-whisper",
}


def draft_counts(sample_dir: Path) -> dict[str, dict[str, float]]:
    """{draft name: {lines, words, speech_s}} for one sample."""
    meta = json.loads((sample_dir / META_FILE).read_text(encoding="utf-8"))
    out: dict[str, dict[str, float]] = {}
    for entry in meta.get("drafts", []):
        path = sample_dir / entry["file"]
        if not path.is_file():
            continue
        draft = load_draft(path)
        by_track: dict[str, list[tuple[int, int]]] = {}
        for line in draft.lines:
            by_track.setdefault(line.track, []).append((line.start_ms, line.end_ms))
        out[draft.name] = {
            "lines": len(draft.lines),
            "words": sum(len(line.text.split()) for line in draft.lines),
            "speech_s": round(sum(total_ms(spans) for spans in by_track.values()) / 1000, 1),
        }
    return out


def coverage(sample_dirs: Sequence[Path]) -> dict[str, Any]:
    calls = {d.name: draft_counts(d) for d in sample_dirs}
    names = sorted({n for counts in calls.values() for n in counts}, key=_order)
    totals: dict[str, dict[str, float]] = {}
    for name in names:
        have = [c[name] for c in calls.values() if name in c]
        totals[name] = {
            "calls": len(have),
            "lines": sum(c["lines"] for c in have),
            "words": sum(c["words"] for c in have),
            "speech_s": round(sum(c["speech_s"] for c in have), 1),
        }
    return {"label": LABEL, "drafts": names, "calls": calls, "totals": totals}


def _order(name: str) -> tuple[int, str]:
    known = list(SHORT_NAMES)
    return (known.index(name), name) if name in known else (len(known), name)


def short(name: str) -> str:
    return SHORT_NAMES.get(name, name)


def format_tables(result: dict[str, Any]) -> str:
    """Per call (words / lines / speech s for each draft) and the totals."""
    names = result["drafts"]
    head = "| call | " + " | ".join(short(n) for n in names) + " |"
    rule = "|---|" + "---:|" * len(names)
    rows = [
        f"Draft transcripts of the golden calls: {LABEL}.",
        "",
        "words / lines / speech s",
        "",
        head,
        rule,
    ]
    for call, counts in result["calls"].items():
        cells = [
            f"{int(c['words'])} / {int(c['lines'])} / {c['speech_s']:g}"
            if (c := counts.get(n))
            else "–"
            for n in names
        ]
        rows.append(f"| {call} | " + " | ".join(cells) + " |")
    rows += [
        "",
        "Totals",
        "",
        "| draft | calls | words | lines | speech s |",
        "|---|---:|---:|---:|---:|",
    ]
    for n in names:
        t = result["totals"][n]
        counts = f"{int(t['calls'])} | {int(t['words'])} | {int(t['lines'])}"
        rows.append(f"| {short(n)} | {counts} | {t['speech_s']:g} |")
    return "\n".join(rows)


def sahayak_dirs(sample_ids: Sequence[str] = (), root: Path = GOLDEN_DIR) -> list[Path]:
    from smriti_eval.candidates import call_dirs

    return call_dirs(sample_ids, root)

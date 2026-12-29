"""Eval results in the database (plan 16.3): `make eval` writes a JSON file per suite;
`import_result` keeps only numbers and labels (never questions, references or
transcripts) so the admin dashboard can chart them over time.

Imported by `make eval` itself (local database), `python -m smriti_backend.cli
eval-import <files>`, or an admin uploading the file (`POST /admin/eval-runs`).
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.metrics.models import EvalRun

# Suites shown on the dashboard, in order; "summaries" has no golden set yet (plan 9.1).
SUITES: dict[str, str] = {
    "asr": "Transcription (ASR)",
    "qa": "Search",
    "summaries": "Summaries",
    "actions": "Action points",
    "answers": "Q&A",
    "asr-turns": "Transcription per speaker turn",
    "sarvam-reference": "Agreement with Sarvam (not accuracy)",
    "llm-compare": "Claude vs on-prem LLM, same meetings",
    "separation-test-set": "Speaker separation on labelled blocks",
    "speaker_separation": "Speaker separation on corrected meetings",
}
# Where each suite keeps its per-sample rows.
SAMPLE_KEYS = ("samples", "questions", "meetings", "follow_ups", "tracks")
# Per-sample labels kept besides numbers (written by the golden set's authors or code).
SAMPLE_LABELS = ("id", "reference_status", "meeting_type", "status")
PROVIDER_KEYS = ("asr_provider", "llm_provider", "provider")
MODEL_KEYS = ("transcriber", "model", "asr_model")
MAX_KEY = 120


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def flatten_numbers(data: object, prefix: str = "", depth: int = 0) -> dict[str, float]:
    """Every number in nested dicts as {"a.b": 1.0}; strings and lists are dropped."""
    out: dict[str, float] = {}
    if not isinstance(data, dict) or depth > 4:
        return out
    for key, value in data.items():
        name = f"{prefix}{key}"[:MAX_KEY]
        number = _number(value)
        if number is not None:
            out[name] = number
        elif isinstance(value, dict):
            out.update(flatten_numbers(value, f"{name}.", depth + 1))
    return out


def _uuid(value: object) -> str | None:
    try:
        return str(uuid.UUID(str(value))) if value else None
    except ValueError:
        return None


def _sample(row: object) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    out: dict[str, Any] = {
        k: str(row[k])[:100] for k in SAMPLE_LABELS if isinstance(row.get(k), str)
    }
    if isinstance(row.get("answerable"), bool):
        out["answerable"] = row["answerable"]
    cid = _uuid(row.get("conversation_id"))
    if cid:
        out["conversation_id"] = cid
    for key, value in row.items():
        number = _number(value)
        if number is not None:
            out[str(key)[:MAX_KEY]] = number
    return out


def _first(config: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = config.get(key)
        if value not in (None, "", "None", "()"):
            return str(value)
    return None


def sanitize(data: dict[str, Any]) -> dict[str, Any]:
    """The numbers-only form of one eval result file."""
    suite = str(data.get("suite") or "")[:40]
    if not suite:
        raise ValueError("not an eval result: no suite")
    try:
        run_at = datetime.fromisoformat(str(data["run_at"]))
    except (KeyError, ValueError) as exc:
        raise ValueError("not an eval result: no run_at") from exc
    config = data.get("config") if isinstance(data.get("config"), dict) else {}
    git = data.get("git") if isinstance(data.get("git"), dict) else {}
    coverage = data.get("golden_coverage") if isinstance(data.get("golden_coverage"), dict) else {}

    totals = flatten_numbers(data.get("totals"))
    totals.update(flatten_numbers(data.get("normalized_totals"), "normalized."))
    if suite == "asr-turns":
        totals.update(flatten_numbers(data.get("whole"), "whole."))
        totals.update(flatten_numbers(data.get("turns"), "turns."))
    samples: list[dict[str, Any]] = []
    for key in SAMPLE_KEYS:
        rows = data.get(key)
        if isinstance(rows, list):
            samples.extend(s for s in (_sample(r) for r in rows) if s is not None)

    statuses = [s["reference_status"] for s in samples if "reference_status" in s]
    if statuses:
        verified = sum(s == "verified" for s in statuses)
    else:
        verified = coverage.get("verified") if isinstance(coverage.get("verified"), int) else None
    note = coverage.get("note")
    provider = _first(config, PROVIDER_KEYS)
    if provider is None and suite in ("asr", "asr-turns"):
        provider = "faster_whisper"
    return {
        "suite": suite,
        "run_at": run_at,
        "commit": str(git.get("commit") or "")[:40] or None,
        "dirty": bool(git.get("dirty")),
        "provider": provider[:80] if provider else None,
        "model": (_first(config, MODEL_KEYS) or "")[:200] or None,
        "prompts": (str(config["prompts"])[:300] if config.get("prompts") else None),
        "coverage_note": str(note)[:500] if isinstance(note, str) else None,
        "verified_samples": verified,
        "sample_count": len(samples),
        "totals": totals,
        "samples": samples,
    }


def import_result(db: Session, data: dict[str, Any], source_file: str | None = None) -> EvalRun:
    """Store one result (numbers only). Importing the same run again replaces it."""
    clean = sanitize(data)
    existing = db.scalar(
        select(EvalRun).where(
            EvalRun.suite == clean["suite"],
            EvalRun.run_at == clean["run_at"],
            EvalRun.provider.is_(None)
            if clean["provider"] is None
            else EvalRun.provider == clean["provider"],
        )
    )
    if existing is not None:
        db.delete(existing)
        db.flush()
    run = EvalRun(id=uuid.uuid4(), source_file=(source_file or "")[:255] or None, **clean)
    db.add(run)
    db.flush()
    return run


def run_out(run: EvalRun, with_samples: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": str(run.id),
        "suite": run.suite,
        "run_at": run.run_at.isoformat(),
        "commit": run.commit,
        "dirty": run.dirty,
        "provider": run.provider,
        "model": run.model,
        "prompts": run.prompts,
        "coverage_note": run.coverage_note,
        "verified_samples": run.verified_samples,
        "sample_count": run.sample_count,
        "totals": run.totals,
    }
    if with_samples:
        out["samples"] = run.samples
    return out

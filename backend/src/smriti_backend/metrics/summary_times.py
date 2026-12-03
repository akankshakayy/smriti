"""Where summary time goes (plan 10.25): for the newest meetings with a summary, how
long each step after the transcript took, and each LLM purpose's calls and time.
Numbers only (purposes are fixed names written by code), never meeting text.

    GET /admin/performance/summary-times?limit=10    admins, audited
    the supervisor logs it once at every start (`SUMMARY TIMES {...}`), for the
    deployment, which has no shell
"""

import statistics
import uuid
from collections import defaultdict
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from smriti_backend.llm.models import LLMSnapshot
from smriti_backend.metrics.meeting import Rates, meeting_metrics
from smriti_backend.summaries.models import Summary

# The stages between a ready transcript and finished action points, in pipeline order.
STAGES = ("screen", "summarize", "evaluate_summary", "extract_actions", "follow_up", "index")
# LLM purposes that belong to summaries and action points.
PURPOSES = (
    "summarize.extract",
    "summarize.merge",
    "summary.evaluate",
    "actions.extract",
    "actions.verify",
    "actions.follow_up",
    "actions.follow_up_verify",
)
DEFAULT_LIMIT = 10
MAX_LIMIT = 50


def newest_summarized(
    db: Session, limit: int, organization_id: uuid.UUID | None
) -> list[uuid.UUID]:
    """The meetings whose newest summary is newest (one row per meeting)."""
    newest = func.max(Summary.created_at)
    stmt = select(Summary.conversation_id).group_by(Summary.conversation_id)
    if organization_id is not None:
        stmt = stmt.where(Summary.organization_id == organization_id)
    return list(db.scalars(stmt.order_by(newest.desc()).limit(limit)))


def _llm(db: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, dict[str, Any]]]:
    out: dict[uuid.UUID, dict[str, dict[str, Any]]] = defaultdict(dict)
    rows = db.execute(
        select(
            LLMSnapshot.conversation_id,
            LLMSnapshot.purpose,
            LLMSnapshot.provider,
            func.count(),
            func.sum(LLMSnapshot.latency_ms),
            func.max(LLMSnapshot.latency_ms),
            func.sum(LLMSnapshot.prompt_tokens),
            func.sum(LLMSnapshot.completion_tokens),
        )
        .where(LLMSnapshot.conversation_id.in_(ids), LLMSnapshot.purpose.in_(PURPOSES))
        .group_by(LLMSnapshot.conversation_id, LLMSnapshot.purpose, LLMSnapshot.provider)
    )
    for cid, purpose, provider, calls, total, longest, p_tok, c_tok in rows:
        s = out[cid].setdefault(
            purpose,
            {"calls": 0, "latency_ms": 0, "max_ms": 0, "prompt_tokens": 0,
             "completion_tokens": 0, "providers": []},
        )  # fmt: skip
        s["calls"] += calls
        s["latency_ms"] += int(total or 0)
        s["max_ms"] = max(s["max_ms"], int(longest or 0))
        s["prompt_tokens"] += int(p_tok or 0)
        s["completion_tokens"] += int(c_tok or 0)
        s["providers"] = sorted({*s["providers"], provider})
    return out


def _median(values: list[int | None]) -> int | None:
    known = [v for v in values if v is not None]
    return round(statistics.median(known)) if known else None


def summary_times(
    db: Session,
    rates: Rates,
    limit: int = DEFAULT_LIMIT,
    organization_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    ids = newest_summarized(db, max(1, min(limit, MAX_LIMIT)), organization_id)
    metrics = meeting_metrics(db, ids, rates)
    llm = _llm(db, ids)
    meetings = []
    for cid in ids:
        m = metrics.get(cid)
        if m is None:
            continue
        jobs = {s["stage"]: s for s in m["stages"]}
        t = m["timeline"]
        to_summary, to_transcript = t["to_summary_ms"], t["to_transcript_ms"]
        meetings.append(
            {
                "conversation_id": str(cid),
                "audio_ms": m["audio"]["duration_ms"],
                "segments": m["transcription"]["segments"],
                "to_transcript_ms": to_transcript,
                "to_summary_ms": to_summary,
                "to_action_points_ms": t["to_action_points_ms"],
                # Transcript ready -> summary stored: the part summaries are responsible for.
                "transcript_to_summary_ms": (
                    to_summary - to_transcript
                    if to_summary is not None and to_transcript is not None
                    else None
                ),
                "stages": {
                    st: {
                        "queue_wait_ms": jobs[st]["queue_wait_ms"],
                        "run_ms": jobs[st]["run_ms"],
                        "attempts": jobs[st]["attempts"],
                        "status": jobs[st]["status"],
                    }
                    for st in STAGES
                    if st in jobs
                },
                "llm": {p: llm[cid][p] for p in PURPOSES if p in llm.get(cid, {})},
                "pass_rate": m["quality"]["pass_rate"],
                "verifier_drops": m["quality"]["verifier_drops"],
            }
        )
    median = {
        "audio_ms": _median([x["audio_ms"] for x in meetings]),
        "to_transcript_ms": _median([x["to_transcript_ms"] for x in meetings]),
        "to_summary_ms": _median([x["to_summary_ms"] for x in meetings]),
        "to_action_points_ms": _median([x["to_action_points_ms"] for x in meetings]),
        "transcript_to_summary_ms": _median([x["transcript_to_summary_ms"] for x in meetings]),
        "stages": {
            st: {
                k: _median([x["stages"].get(st, {}).get(k) for x in meetings])
                for k in ("queue_wait_ms", "run_ms")
            }
            for st in STAGES
        },
        "llm_ms": {
            p: _median([x["llm"][p]["latency_ms"] for x in meetings if p in x["llm"]])
            for p in PURPOSES
        },
        "llm_calls": {
            p: _median([x["llm"][p]["calls"] for x in meetings if p in x["llm"]]) for p in PURPOSES
        },
    }
    return {"meetings": meetings, "count": len(meetings), "median": median}


def log_line(report: dict[str, Any]) -> dict[str, Any]:
    """The report without meeting ids, for the deployment log."""
    return {
        "count": report["count"],
        "median": report["median"],
        "meetings": [
            {k: v for k, v in m.items() if k != "conversation_id"} for m in report["meetings"]
        ],
    }

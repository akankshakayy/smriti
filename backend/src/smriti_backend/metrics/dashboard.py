"""The admin performance dashboard (plans 16.2, 16.7): totals, averages and series
across meetings in a date range. Numbers, ids and provider/model/prompt names
only; error types, never messages."""

import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import InstrumentedAttribute, Session

from smriti_backend.asr_usage import usage as sarvam_usage
from smriti_backend.cloud import CLOUD_ASR_PROVIDERS
from smriti_backend.conversations.models import Conversation
from smriti_backend.jobs.models import Job
from smriti_backend.jobs.states import JobStatus
from smriti_backend.llm.models import LLMSnapshot, SnapshotStatus
from smriti_backend.metrics.meeting import Rates, cost_block, is_cloud_llm, meeting_metrics, step_of
from smriti_backend.metrics.models import TranscriptionRun
from smriti_backend.settings import Settings
from smriti_backend.speaker_id.enrollment_admin import enrolled_users
from smriti_backend.speaker_id.evaluation import suggestion_quality
from smriti_backend.telemetry.events import EventType
from smriti_backend.telemetry.models import TelemetryEvent


def _mean(values: Iterable[float | int | None]) -> float | None:
    xs = [float(v) for v in values if v is not None]
    return round(sum(xs) / len(xs), 3) if xs else None


def _p95(values: Iterable[float | int | None]) -> float | None:
    xs = sorted(float(v) for v in values if v is not None)
    if not xs:
        return None
    return xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))]


def _ms(a: datetime | None, b: datetime | None) -> int | None:
    if a is None or b is None:
        return None
    return max(0, round((b - a).total_seconds() * 1000))


def window(
    start: date | None, end: date | None, tz: ZoneInfo, today: date
) -> tuple[datetime, datetime, date, date]:
    """[from, to) in UTC for local days start..end (default: the last 30 days)."""
    end = end or today
    start = start or end - timedelta(days=29)
    if start > end:
        start, end = end, start
    lo = datetime.combine(start, time.min, tz).astimezone(UTC)
    hi = datetime.combine(end + timedelta(days=1), time.min, tz).astimezone(UTC)
    return lo, hi, start, end


def _llm_group(rows: list[tuple[Any, ...]], rates: Rates) -> dict[str, Any]:
    latencies = [r[5] for r in rows]
    costs = [r[6] for r in rows if r[6] is not None]
    return {
        "calls": len(rows),
        "errors": sum(r[2] == SnapshotStatus.ERROR for r in rows),
        "prompt_tokens": sum(r[3] or 0 for r in rows),
        "completion_tokens": sum(r[4] or 0 for r in rows),
        "avg_latency_ms": _mean(latencies),
        "p95_latency_ms": _p95(latencies),
        "cost_usd": round(sum(costs), 4) if costs else None,
        # Claude CLI: API-equivalent estimate, not charged (subscription).
        "cost_inr_estimate": rates.claude_inr(sum(costs)) if costs else None,
    }


def dashboard(
    db: Session,
    settings: Settings,
    start: date | None = None,
    end: date | None = None,
    now: datetime | None = None,
    *,
    organization_id: uuid.UUID,
    operator: bool = False,
) -> dict[str, Any]:
    """One organization's numbers (plan 22.1). Install-level rows (jobs and LLM calls
    about no meeting) and the Sarvam meter count only for the operator."""
    tz = ZoneInfo(settings.local_timezone)

    def own(column: InstrumentedAttribute[Any]) -> ColumnElement[bool]:
        mine: ColumnElement[bool] = column == organization_id
        return or_(mine, column.is_(None)) if operator else mine

    now = now or datetime.now(UTC)
    lo, hi, first_day, last_day = window(start, end, tz, now.astimezone(tz).date())
    rates = Rates.of(settings)

    def day(d: datetime) -> str:
        return d.astimezone(tz).date().isoformat()

    # --- meetings in range and their per-meeting numbers ---------------------------
    convs = list(
        db.execute(
            select(Conversation.id, Conversation.created_at)
            .where(Conversation.created_at >= lo, Conversation.created_at < hi)
            .where(Conversation.organization_id == organization_id)
            .order_by(Conversation.created_at)
        ).all()
    )
    per = meeting_metrics(db, [c for c, _ in convs], rates)
    rows = list(per.values())

    def q(path: str) -> list[Any]:
        out = []
        for m in rows:
            v: Any = m
            for part in path.split("."):
                v = v.get(part) if isinstance(v, dict) else None
            out.append(v)
        return out

    audio_ms = sum(v or 0 for v in q("audio.duration_ms"))
    audio_hours = audio_ms / 3_600_000
    verdicts: Counter[str] = Counter()
    proposals: Counter[str] = Counter()
    edits: dict[str, dict[str, int]] = defaultdict(lambda: {"count": 0, "total_distance": 0})
    captures: Counter[str] = Counter()
    for m in rows:
        verdicts.update(m["quality"]["verdicts"])
        proposals.update(m["quality"]["proposals"])
        for kind, e in m["quality"]["edits"].items():
            edits[kind]["count"] += e["count"]
            edits[kind]["total_distance"] += e["total_distance"]
        captures.update(m["audio"]["captures"])

    # --- speech recognition per provider and model ---------------------------------
    by_asr: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for m in rows:
        t = m["transcription"]
        if t["provider"]:
            by_asr[(t["provider"], t["model"] or "")].append(m)
    asr_groups = [
        {
            "provider": provider,
            "model": model,
            "meetings": len(ms),
            "audio_hours": round(sum(x["audio"]["duration_ms"] or 0 for x in ms) / 3_600_000, 3),
            "avg_real_time_factor": _mean(x["transcription"]["real_time_factor"] for x in ms),
            "avg_processing_ms": _mean(x["transcription"]["processing_ms"] for x in ms),
            "avg_queue_wait_ms": _mean(x["transcription"]["queue_wait_ms"] for x in ms),
            "fallbacks": sum(bool(x["transcription"]["fallback_reason"]) for x in ms),
            "words": sum(x["transcription"]["words"] for x in ms),
            # Reported by the Indic worker (10.17); None for providers that do not.
            "avg_peak_memory_mb": _mean(x["transcription"]["peak_memory_mb"] for x in ms),
            "max_peak_memory_mb": max(
                (x["transcription"]["peak_memory_mb"] or 0 for x in ms), default=0
            )
            or None,
            "threads": max((x["transcription"]["threads"] or 0 for x in ms), default=0) or None,
            "avg_speakers_ms": _mean(x["speed"]["speakers_ms"] for x in ms),
            "avg_screening_ms": _mean(x["speed"]["screening_ms"] for x in ms),
            "avg_summary_ms": _mean(x["speed"]["summary_ms"] for x in ms),
            "avg_action_points_ms": _mean(x["speed"]["action_points_ms"] for x in ms),
        }
        for (provider, model), ms in sorted(by_asr.items())
    ]
    fallback_reasons = Counter(
        m["transcription"]["fallback_reason"] for m in rows if m["transcription"]["fallback_reason"]
    )

    # --- every LLM call in range, with or without a meeting -------------------------
    snaps = list(
        db.execute(
            select(
                LLMSnapshot.provider,
                LLMSnapshot.model,
                LLMSnapshot.status,
                LLMSnapshot.prompt_tokens,
                LLMSnapshot.completion_tokens,
                LLMSnapshot.latency_ms,
                LLMSnapshot.cost_usd,
                LLMSnapshot.template_name,
                LLMSnapshot.template_version,
                LLMSnapshot.purpose,
                LLMSnapshot.created_at,
            )
            .where(LLMSnapshot.created_at >= lo, LLMSnapshot.created_at < hi)
            .where(own(LLMSnapshot.organization_id))
        ).all()
    )
    by_model: dict[tuple[str, str], list[tuple[Any, ...]]] = defaultdict(list)
    by_prompt: dict[str, list[tuple[Any, ...]]] = defaultdict(list)
    by_step: dict[str, list[tuple[Any, ...]]] = defaultdict(list)
    for s in snaps:
        by_model[(s[0], s[1])].append(s)
        by_prompt[f"{s[7]}@{s[8]}"].append(s)
        by_step[step_of(s[9])].append(s)
    llm = {
        "by_model": [
            {"provider": p, "model": mo, **_llm_group(v, rates)}
            for (p, mo), v in sorted(by_model.items())
        ],
        "by_prompt": [{"prompt": k, **_llm_group(v, rates)} for k, v in sorted(by_prompt.items())],
        "by_step": [{"step": k, **_llm_group(v, rates)} for k, v in sorted(by_step.items())],
        "total": _llm_group(snaps, rates),
    }

    # --- pipeline health: jobs created in range, and the queue now ------------------
    jobs = list(
        db.scalars(
            select(Job).where(Job.created_at >= lo, Job.created_at < hi, own(Job.organization_id))
        )
    )
    errors: dict[str, Counter[str]] = defaultdict(Counter)
    for props in db.scalars(
        select(TelemetryEvent.properties).where(
            TelemetryEvent.event_type == EventType.PIPELINE_STAGE_FINISHED,
            TelemetryEvent.occurred_at >= lo,
            TelemetryEvent.occurred_at < hi,
            own(TelemetryEvent.organization_id),
        )
    ):
        if props.get("error") and props.get("outcome") in ("retry", "failed"):
            errors[str(props.get("stage"))][str(props["error"])[:100]] += 1
    stage_jobs: dict[str, list[Job]] = defaultdict(list)
    for j in jobs:
        stage_jobs[j.stage].append(j)
    stages = []
    for stage, js in sorted(stage_jobs.items()):
        finished = [j for j in js if j.status in (JobStatus.SUCCEEDED, JobStatus.FAILED)]
        failed = sum(j.status == JobStatus.FAILED for j in js)
        runs = [_ms(j.first_started_at, j.finished_at) for j in finished]
        stages.append(
            {
                "stage": stage,
                "jobs": len(js),
                "succeeded": sum(j.status == JobStatus.SUCCEEDED for j in js),
                "failed": failed,
                "failure_rate": round(failed / len(finished), 3) if finished else None,
                "retries": sum(max(0, j.attempts - 1) for j in js),
                "avg_run_ms": _mean(runs),
                "p95_run_ms": _p95(runs),
                "avg_queue_wait_ms": _mean(_ms(j.created_at, j.first_started_at) for j in js),
                "error_types": dict(errors.get(stage, {})),
            }
        )
    queue_now = dict(
        db.execute(
            select(Job.stage, func.count())
            .where(Job.status == JobStatus.PENDING, own(Job.organization_id))
            .group_by(Job.stage)
        ).all()
    )
    running_now = (
        db.scalar(
            select(func.count()).where(Job.status == JobStatus.RUNNING, own(Job.organization_id))
        )
        or 0
    )
    slowest = sorted(
        (s for s in stages if s["avg_run_ms"] is not None),
        key=lambda s: -(s["avg_run_ms"] or 0),
    )[:5]

    # --- cost by day: where it was spent, not which meeting -------------------------
    days = [
        (first_day + timedelta(days=i)).isoformat() for i in range((last_day - first_day).days + 1)
    ]
    sarvam_s: Counter[str] = Counter()
    onprem_s: Counter[str] = Counter()
    claude: Counter[str] = Counter()
    audio_day: Counter[str] = Counter()
    for created, provider, billed, recog, audio in db.execute(
        select(
            TranscriptionRun.created_at,
            TranscriptionRun.provider,
            TranscriptionRun.billed_seconds,
            TranscriptionRun.recognition_ms,
            TranscriptionRun.audio_ms,
        )
        .where(TranscriptionRun.created_at >= lo, TranscriptionRun.created_at < hi)
        .where(TranscriptionRun.organization_id == organization_id)
    ):
        d = day(created)
        audio_day[d] += (audio or 0) / 3_600_000
        if provider in CLOUD_ASR_PROVIDERS:
            sarvam_s[d] += billed or 0.0
        else:
            onprem_s[d] += (recog or 0) / 1000
    for j in jobs:
        if j.stage == "diarize" and j.status == JobStatus.SUCCEEDED and j.finished_at:
            onprem_s[day(j.finished_at)] += (_ms(j.first_started_at, j.finished_at) or 0) / 1000
    llm_day: dict[str, dict[str, int]] = defaultdict(lambda: {"calls": 0, "tokens": 0, "errors": 0})
    for s in snaps:
        d = day(s[10])
        llm_day[d]["calls"] += 1
        llm_day[d]["tokens"] += (s[3] or 0) + (s[4] or 0)
        llm_day[d]["errors"] += s[2] == SnapshotStatus.ERROR
        if is_cloud_llm(s[0]):
            claude[d] += s[6] or 0.0
        else:
            onprem_s[d] += (s[5] or 0) / 1000
    meetings_day = Counter(day(created) for _, created in convs)
    failed_day = Counter(
        day(j.finished_at) for j in jobs if j.status == JobStatus.FAILED and j.finished_at
    )
    series = []
    for d in days:
        c = cost_block(sarvam_s[d], claude[d] or None, onprem_s[d], rates)
        series.append(
            {
                "day": d,
                "meetings": meetings_day[d],
                "audio_hours": round(audio_day[d], 3),
                "llm_calls": llm_day[d]["calls"],
                "llm_tokens": llm_day[d]["tokens"],
                "llm_errors": llm_day[d]["errors"],
                "failed_jobs": failed_day[d],
                "cost_inr": c["total_inr"],
                "sarvam_inr": c["sarvam_inr"],
                "claude_inr_estimate": c["claude_inr_estimate"],
                "onprem_inr": c["onprem_inr"],
                "sarvam_seconds": c["sarvam_seconds"],
                "onprem_compute_seconds": c["onprem_compute_seconds"],
            }
        )
    months: dict[str, dict[str, float]] = defaultdict(
        lambda: {
            "cost_inr": 0.0,
            "claude_inr_estimate": 0.0,
            "meetings": 0,
            "audio_hours": 0.0,
            "sarvam_seconds": 0.0,
        }
    )
    for p in series:
        m = months[p["day"][:7]]
        m["cost_inr"] = round(m["cost_inr"] + p["cost_inr"], 2)
        m["claude_inr_estimate"] = round(
            m["claude_inr_estimate"] + (p["claude_inr_estimate"] or 0.0), 2
        )
        m["meetings"] += p["meetings"]
        m["audio_hours"] = round(m["audio_hours"] + p["audio_hours"], 3)
        m["sarvam_seconds"] = round(m["sarvam_seconds"] + p["sarvam_seconds"], 1)
    total_cost = cost_block(
        sum(sarvam_s.values()), sum(claude.values()) or None, sum(onprem_s.values()), rates
    )
    meter = sarvam_usage(db, settings)

    return {
        "from": first_day.isoformat(),
        "to": last_day.isoformat(),
        "timezone": settings.local_timezone,
        "totals": {
            "meetings": len(rows),
            "audio_hours": round(audio_hours, 3),
            "audio_size_bytes": sum(v or 0 for v in q("audio.size_bytes")),
            "captures": dict(captures),
            "words": sum(v or 0 for v in q("transcription.words")),
            "segments": sum(v or 0 for v in q("transcription.segments")),
            "avg_words_per_meeting": _mean(q("transcription.words")),
            "avg_speakers": _mean(q("transcription.speakers")),
            "avg_real_time_factor": _mean(q("transcription.real_time_factor")),
            "avg_queue_wait_ms": _mean(q("transcription.queue_wait_ms")),
            "avg_processing_ms": _mean(q("transcription.processing_ms")),
            "avg_to_transcript_ms": _mean(q("timeline.to_transcript_ms")),
            "avg_to_summary_ms": _mean(q("timeline.to_summary_ms")),
            "avg_to_action_points_ms": _mean(q("timeline.to_action_points_ms")),
            "fallbacks": sum(fallback_reasons.values()),
            "fallback_reasons": dict(fallback_reasons),
            "word_confidence_meetings": sum(bool(v) for v in q("transcription.word_confidence")),
            "pii_spans": sum(v or 0 for v in q("screening.pii_spans")),
            "instruction_flags": sum(v or 0 for v in q("screening.instruction_flags")),
        },
        "quality": {
            "verdicts": dict(verdicts),
            "avg_pass_rate": _mean(q("quality.pass_rate")),
            "action_points": sum(v or 0 for v in q("quality.action_points")),
            "assignees": sum(v or 0 for v in q("quality.assignees")),
            "assignees_confirmed": sum(v or 0 for v in q("quality.assignees_confirmed")),
            "verifier_drops": sum(v or 0 for v in q("quality.verifier_drops")),
            "proposals": dict(proposals),
            "edits": dict(edits),
        },
        "asr": asr_groups,
        # Speaker suggestions judged by people's confirmations (plan 10.15).
        "speaker_suggestions": {
            **suggestion_quality(db, lo, hi, tz, organization_id),
            # Active users with a voiceprint now (10.12 follow-up).
            "enrolled_users": enrolled_users(db, organization_id),
        },
        "llm": llm,
        "pipeline": {
            "stages": stages,
            "queue_now": queue_now,
            "running_now": running_now,
            "slowest": [{"stage": s["stage"], "avg_run_ms": s["avg_run_ms"]} for s in slowest],
        },
        "cost": {
            **total_cost,
            "per_meeting_inr": round(total_cost["total_inr"] / len(rows), 2) if rows else None,
            "per_audio_hour_inr": round(total_cost["total_inr"] / audio_hours, 2)
            if audio_hours
            else None,
            "months": [{"month": k, **v} for k, v in sorted(months.items())],
            "rates": {
                "sarvam_inr_per_audio_hour": rates.sarvam_inr_per_audio_hour,
                "onprem_inr_per_compute_hour": rates.onprem_inr_per_compute_hour,
                "usd_to_inr": rates.usd_to_inr,
            },
            # Install-wide (the Sarvam account): the operator only.
            "sarvam_meter": None
            if not operator
            else {
                "today_hours": meter.today_hours,
                "month_hours": meter.month_hours,
                "budget_hours": meter.budget_hours,
                "budget_percent": meter.percent,
            },
        },
        "series": series,
        "meetings": [
            {
                "conversation_id": m["conversation_id"],
                "created_at": m["created_at"],
                "meeting_type": m["meeting_type"],
                "audio_ms": m["audio"]["duration_ms"],
                "provider": m["transcription"]["provider"],
                "real_time_factor": m["transcription"]["real_time_factor"],
                "words": m["transcription"]["words"],
                "llm_calls": sum(s["calls"] for s in m["ai_steps"]),
                "cost_inr": m["cost"]["total_inr"],
                "fallback": bool(m["transcription"]["fallback_reason"]),
            }
            for m in reversed(rows)
        ],
    }

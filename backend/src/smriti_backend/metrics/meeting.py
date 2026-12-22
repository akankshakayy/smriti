"""Per-meeting performance numbers (plan 16.7), computed for a batch of meetings so
the admin dashboard reuses them. Numbers, ids, provider and model names only:
never meeting text, titles or error messages (only error types).

Callers check access first: the owner's endpoint goes through
`access.dependencies`, the admin dashboard is admin-only. The queries here filter
by the given conversation ids.
"""

import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from smriti_backend.actions.models import (
    ActionExtraction,
    ActionFollowUp,
    ActionPoint,
    ActionPointAssignee,
    StatusProposal,
)
from smriti_backend.cloud import CLOUD_ASR_PROVIDERS, CLOUD_LLM_PROVIDERS
from smriti_backend.conversations.confidence import SegmentWords
from smriti_backend.conversations.models import (
    Conversation,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.conversations.versions import current_transcript_ids
from smriti_backend.guardrails.models import InstructionFlag
from smriti_backend.jobs.models import Job
from smriti_backend.jobs.states import JobStatus
from smriti_backend.llm.models import LLMSnapshot, SnapshotStatus
from smriti_backend.metrics.models import EvalRun, TranscriptionRun
from smriti_backend.pii.models import PiiSpan
from smriti_backend.recordings.models import AudioTrack
from smriti_backend.settings import Settings
from smriti_backend.summaries.models import Summary, SummaryItem
from smriti_backend.telemetry.events import EventType
from smriti_backend.telemetry.models import TelemetryEvent

# The AI steps shown per meeting: snapshot purpose prefix -> (step, the job stage whose
# retries and failures belong to it, or None).
AI_STEPS: tuple[tuple[str, str, str | None], ...] = (
    ("summarize.", "summary", "summarize"),
    ("summary.evaluate", "evaluator", "evaluate_summary"),
    ("actions.extract", "action_extraction", "extract_actions"),
    ("actions.verify", "verification", None),
    ("actions.follow_up", "follow_up", "follow_up"),
    ("qa", "qa", "answer_question"),
    ("context.", "context_summaries", None),
    ("search.", "embeddings", "index"),
)
STEP_ORDER = [step for _, step, _ in AI_STEPS]
EDIT_KINDS = {
    EventType.TRANSCRIPT_EDITED: "transcript",
    EventType.SUMMARY_ITEM_EDITED: "summary",
    EventType.ACTION_POINT_EDITED: "action_point",
}
VERDICTS = ("supported", "partial", "unsupported")
# What actions.extraction / actions.follow_up write when the separate verifier rejects.
VERIFIER_DROP = "not supported by its cited lines"


def drop_reasons(dropped: Iterable[dict[str, Any]] | None) -> dict[str, int]:
    return dict(
        Counter(f"{d.get('what') or 'item'}: {d.get('why') or 'unknown'}" for d in dropped or [])
    )


def step_of(purpose: str) -> str:
    for prefix, step, _ in AI_STEPS:
        if purpose.startswith(prefix):
            return step
    return "other"


def is_cloud_llm(provider: str) -> bool:
    return provider in CLOUD_LLM_PROVIDERS


def _ms(a: datetime | None, b: datetime | None) -> int | None:
    if a is None or b is None:
        return None
    return max(0, round((b - a).total_seconds() * 1000))


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


@dataclass(frozen=True)
class Rates:
    sarvam_inr_per_audio_hour: float | None
    onprem_inr_per_compute_hour: float | None
    usd_to_inr: float | None

    @classmethod
    def of(cls, settings: Settings) -> "Rates":
        return cls(
            settings.sarvam_inr_per_audio_hour,
            settings.onprem_inr_per_compute_hour,
            settings.usd_to_inr,
        )

    def claude_inr(self, usd: float | None) -> float | None:
        """Claude CLI's reported total_cost_usd in rupees: an API-equivalent estimate
        (the subscription is not charged per call)."""
        if usd is None or self.usd_to_inr is None:
            return None
        return round(usd * self.usd_to_inr, 2)


def cost_block(
    sarvam_seconds: float, claude_usd: float | None, onprem_seconds: float, rates: Rates
) -> dict[str, Any]:
    """Cost in rupees. Sarvam: billed seconds x SARVAM_INR_PER_AUDIO_HOUR; on premises:
    compute seconds x ONPREM_INR_PER_COMPUTE_HOUR (unset: only the time is shown).
    `total_inr` is what is actually charged (Sarvam + on premises); Claude CLI runs on
    a subscription, so its reported cost is kept apart as an API-equivalent estimate
    (`claude_inr_estimate`, converted with USD_TO_INR). A rate that is needed but not
    set is listed in `rates_missing`."""
    sarvam_inr = (
        sarvam_seconds / 3600 * rates.sarvam_inr_per_audio_hour
        if rates.sarvam_inr_per_audio_hour is not None
        else None
    )
    onprem_inr = (
        onprem_seconds / 3600 * rates.onprem_inr_per_compute_hour
        if rates.onprem_inr_per_compute_hour is not None
        else None
    )
    missing = []
    if sarvam_seconds and sarvam_inr is None:
        missing.append("SARVAM_INR_PER_AUDIO_HOUR")
    if onprem_seconds and onprem_inr is None:
        missing.append("ONPREM_INR_PER_COMPUTE_HOUR")
    if claude_usd and rates.usd_to_inr is None:
        missing.append("USD_TO_INR")
    total = sum(x for x in (sarvam_inr, onprem_inr) if x is not None)
    return {
        "sarvam_seconds": round(sarvam_seconds, 1),
        "sarvam_inr": round(sarvam_inr, 2) if sarvam_inr is not None else None,
        "claude_usd": round(claude_usd, 4) if claude_usd is not None else None,
        "claude_inr_estimate": rates.claude_inr(claude_usd),
        "onprem_compute_seconds": round(onprem_seconds, 1),
        "onprem_inr": round(onprem_inr, 2) if onprem_inr is not None else None,
        "total_inr": round(total, 2),
        "rates_missing": missing,
    }


def golden_scores(db: Session, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, dict[str, Any]]:
    """WER / CER / missed speech of each meeting's verified golden sample, from the
    newest ASR eval run per provider that scored it."""
    wanted = {str(i) for i in ids}
    out: dict[uuid.UUID, dict[str, Any]] = {}
    seen: set[tuple[str, str | None]] = set()
    runs = db.scalars(select(EvalRun).where(EvalRun.suite == "asr").order_by(EvalRun.run_at.desc()))
    for run in runs:
        for sample in run.samples:
            cid = sample.get("conversation_id")
            if cid not in wanted or sample.get("reference_status") != "verified":
                continue
            if (cid, run.provider) in seen:
                continue
            seen.add((cid, run.provider))
            entry = out.setdefault(uuid.UUID(cid), {"sample": sample.get("id"), "by_provider": []})
            entry["by_provider"].append(
                {
                    "provider": run.provider,
                    "run_at": _iso(run.run_at),
                    "wer": sample.get("wer"),
                    "cer": sample.get("cer"),
                    "missed_speech_ratio": sample.get("missed_speech_ratio"),
                }
            )
    return out


def _sum_ms(*values: int | None) -> int | None:
    """The sum of the known values; None if none is known."""
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def meeting_metrics(
    db: Session, conversation_ids: Sequence[uuid.UUID], rates: Rates
) -> dict[uuid.UUID, dict[str, Any]]:
    """Every number for each meeting, keyed by conversation id."""
    ids = list(dict.fromkeys(conversation_ids))
    if not ids:
        return {}
    conversations = {
        c.id: c for c in db.scalars(select(Conversation).where(Conversation.id.in_(ids)))
    }
    current = dict(
        db.execute(
            select(Transcript.conversation_id, Transcript.id).where(
                Transcript.id.in_(current_transcript_ids()), Transcript.conversation_id.in_(ids)
            )
        ).all()
    )
    transcripts: dict[uuid.UUID, list[Transcript]] = defaultdict(list)
    for t in db.scalars(
        select(Transcript)
        .where(Transcript.conversation_id.in_(ids))
        .order_by(Transcript.created_at)
    ):
        transcripts[t.conversation_id].append(t)

    tracks: dict[uuid.UUID, list[AudioTrack]] = defaultdict(list)
    for tr in db.scalars(select(AudioTrack).where(AudioTrack.conversation_id.in_(ids))):
        tracks[tr.conversation_id].append(tr)

    runs: dict[uuid.UUID, list[TranscriptionRun]] = defaultdict(list)
    for run in db.scalars(
        select(TranscriptionRun)
        .where(TranscriptionRun.conversation_id.in_(ids))
        .order_by(TranscriptionRun.created_at)
    ):
        runs[run.conversation_id].append(run)

    jobs: dict[uuid.UUID, list[Job]] = defaultdict(list)
    for job in db.scalars(select(Job).where(Job.conversation_id.in_(ids)).order_by(Job.created_at)):
        if job.conversation_id is not None:
            jobs[job.conversation_id].append(job)

    cur_ids = list(current.values())
    words = func.coalesce(
        func.array_length(
            func.regexp_split_to_array(func.btrim(TranscriptSegment.text), r"\s+"), 1
        ),
        0,
    )
    seg_rows = db.execute(
        select(
            TranscriptSegment.transcript_id,
            func.count(),
            func.sum(words),
            func.count(func.distinct(TranscriptSegment.speaker_label)),
        )
        .where(TranscriptSegment.transcript_id.in_(cur_ids))
        .group_by(TranscriptSegment.transcript_id)
    ).all()
    seg_stats = {tid: (n, int(w or 0), spk) for tid, n, w, spk in seg_rows}
    languages: dict[uuid.UUID, Counter[str]] = defaultdict(Counter)
    for tid, lang, n in db.execute(
        select(TranscriptSegment.transcript_id, TranscriptSegment.language, func.count())
        .where(TranscriptSegment.transcript_id.in_(cur_ids))
        .group_by(TranscriptSegment.transcript_id, TranscriptSegment.language)
    ):
        languages[tid][lang or "unknown"] += n

    raw_ids = [t.id for ts in transcripts.values() for t in ts if t.kind == TranscriptKind.RAW_ASR]
    with_words = set(
        db.scalars(
            select(SegmentWords.transcript_id)
            .where(SegmentWords.transcript_id.in_(raw_ids))
            .distinct()
        )
    )

    pii: dict[uuid.UUID, Counter[str]] = defaultdict(Counter)
    for tid, kind, n in db.execute(
        select(PiiSpan.transcript_id, PiiSpan.kind, func.count())
        .where(PiiSpan.transcript_id.in_(cur_ids))
        .group_by(PiiSpan.transcript_id, PiiSpan.kind)
    ):
        pii[tid][kind] += n
    flags = dict(
        db.execute(
            select(InstructionFlag.transcript_id, func.count())
            .where(InstructionFlag.transcript_id.in_(cur_ids))
            .group_by(InstructionFlag.transcript_id)
        ).all()
    )

    snaps: dict[uuid.UUID, list[tuple[Any, ...]]] = defaultdict(list)
    for row in db.execute(
        select(
            LLMSnapshot.conversation_id,
            LLMSnapshot.purpose,
            LLMSnapshot.provider,
            LLMSnapshot.model,
            LLMSnapshot.status,
            LLMSnapshot.prompt_tokens,
            LLMSnapshot.completion_tokens,
            LLMSnapshot.latency_ms,
            LLMSnapshot.cost_usd,
        ).where(LLMSnapshot.conversation_id.in_(ids))
    ):
        snaps[row[0]].append(row[1:])

    summaries = {
        s.transcript_id: s
        for s in db.scalars(
            select(Summary).where(Summary.transcript_id.in_(cur_ids), Summary.replaced_at.is_(None))
        )
    }
    verdicts: dict[uuid.UUID, Counter[str]] = defaultdict(Counter)
    for sid, verdict, n in db.execute(
        select(SummaryItem.summary_id, SummaryItem.verdict, func.count())
        .where(SummaryItem.summary_id.in_([s.id for s in summaries.values()]))
        .group_by(SummaryItem.summary_id, SummaryItem.verdict)
    ):
        verdicts[sid][verdict or "unchecked"] += n

    extractions = {
        e.transcript_id: e
        for e in db.scalars(
            select(ActionExtraction).where(ActionExtraction.transcript_id.in_(cur_ids))
        )
    }
    followups = {
        f.transcript_id: f
        for f in db.scalars(select(ActionFollowUp).where(ActionFollowUp.transcript_id.in_(cur_ids)))
    }
    ap_counts: dict[uuid.UUID, list[int]] = defaultdict(lambda: [0, 0, 0])
    for cid, n in db.execute(
        select(ActionPoint.origin_conversation_id, func.count())
        .where(ActionPoint.origin_conversation_id.in_(ids))
        .group_by(ActionPoint.origin_conversation_id)
    ):
        ap_counts[cid][0] = n
    for cid, n, confirmed in db.execute(
        select(
            ActionPoint.origin_conversation_id,
            func.count(),
            func.count().filter(ActionPointAssignee.confirmed.is_(True)),
        )
        .join(ActionPointAssignee, ActionPointAssignee.action_point_id == ActionPoint.id)
        .where(ActionPoint.origin_conversation_id.in_(ids))
        .group_by(ActionPoint.origin_conversation_id)
    ):
        ap_counts[cid][1] = n
        ap_counts[cid][2] = confirmed
    proposals: dict[uuid.UUID, Counter[str]] = defaultdict(Counter)
    for cid, state, n in db.execute(
        select(StatusProposal.conversation_id, StatusProposal.state, func.count())
        .where(StatusProposal.conversation_id.in_(ids))
        .group_by(StatusProposal.conversation_id, StatusProposal.state)
    ):
        proposals[cid][str(state.value if hasattr(state, "value") else state)] += n
    edits: dict[uuid.UUID, dict[str, dict[str, int]]] = defaultdict(dict)
    for cid, etype, n, dist in db.execute(
        select(
            TelemetryEvent.conversation_id,
            TelemetryEvent.event_type,
            func.count(),
            func.coalesce(func.sum(TelemetryEvent.edit_distance), 0),
        )
        .where(
            TelemetryEvent.conversation_id.in_(ids),
            TelemetryEvent.event_type.in_(list(EDIT_KINDS)),
        )
        .group_by(TelemetryEvent.conversation_id, TelemetryEvent.event_type)
    ):
        edits[cid][EDIT_KINDS[etype]] = {"count": n, "total_distance": int(dist)}

    golden = golden_scores(db, ids)

    out: dict[uuid.UUID, dict[str, Any]] = {}
    for cid in ids:
        conv = conversations.get(cid)
        if conv is None:
            continue
        cur = current.get(cid)
        conv_jobs = jobs.get(cid, [])
        conv_runs = runs.get(cid, [])
        latest_run = conv_runs[-1] if conv_runs else None
        conv_tracks = tracks.get(cid, [])

        # Audio: the tracks' files, with durations from the newest transcription.
        dur = {t["source"]: t.get("duration_ms") for t in (latest_run.tracks if latest_run else [])}
        audio_tracks = [
            {
                "source": tr.source.value,
                # Recording part (10.22); the newest run's durations are its own parts'.
                "part": tr.part,
                "capture": tr.capture,
                "content_type": tr.content_type,
                "size_bytes": tr.size_bytes,
                "duration_ms": dur.get(tr.source.value),
            }
            for tr in sorted(conv_tracks, key=lambda t: (t.part, t.source.value))
        ]
        audio_ms = latest_run.audio_ms if latest_run else None

        # Pipeline stages: each stage's newest job.
        newest: dict[str, Job] = {}
        retries: Counter[str] = Counter()
        failed_jobs: Counter[str] = Counter()
        for job in conv_jobs:
            newest[job.stage] = job
            retries[job.stage] += max(0, job.attempts - 1)
            failed_jobs[job.stage] += job.status == JobStatus.FAILED
        stages = [
            {
                "stage": stage,
                "status": job.status.value,
                "attempts": job.attempts,
                "queue_wait_ms": _ms(job.created_at, job.first_started_at),
                "run_ms": _ms(job.first_started_at, job.finished_at),
            }
            for stage, job in newest.items()
        ]

        tjob = newest.get("transcribe")
        processing_ms = _ms(tjob.first_started_at, tjob.finished_at) if tjob else None
        remote = newest.get("transcribe_indic")
        if remote is not None and (tjob is None or remote.created_at >= tjob.created_at):
            # The Indic worker transcribed it (10.17): its run plus writing the result.
            ingest = newest.get("ingest_transcription")
            processing_ms = _sum_ms(
                _ms(remote.first_started_at, remote.finished_at),
                _ms(ingest.first_started_at, ingest.finished_at) if ingest else None,
            )

        def run_of(*job_stages: str, jobs: dict[str, Job] = newest) -> int | None:
            return _sum_ms(
                *(
                    _ms(j.first_started_at, j.finished_at)
                    for st in job_stages
                    if (j := jobs.get(st)) is not None and j.status == JobStatus.SUCCEEDED
                )
            )

        recognition_ms = latest_run.recognition_ms if latest_run else None
        basis = recognition_ms if recognition_ms is not None else processing_ms
        n_segments, n_words, n_speakers = seg_stats.get(cur, (0, 0, 0)) if cur else (0, 0, 0)
        raws = [t for t in transcripts.get(cid, []) if t.kind == TranscriptKind.RAW_ASR]
        cur_kind = next((t.kind.value for t in transcripts.get(cid, []) if t.id == cur), None)
        transcription = {
            "provider": latest_run.provider
            if latest_run
            else (raws[-1].provider if raws else None),
            "model": latest_run.model if latest_run else (raws[-1].model if raws else None),
            "fallback_reason": latest_run.fallback_reason if latest_run else None,
            "attempts": latest_run.attempts if latest_run else [],
            "versions": len(raws),
            "current_version": cur_kind,
            "queue_wait_ms": _ms(tjob.created_at, tjob.first_started_at) if tjob else None,
            "processing_ms": processing_ms,
            "recognition_ms": recognition_ms,
            "real_time_factor": round(basis / audio_ms, 3) if basis and audio_ms else None,
            "rtf_measured": recognition_ms is not None,
            "words": n_words,
            "segments": n_segments,
            "languages": dict(languages.get(cur, {})) if cur else {},
            "track_languages": [
                {k: t.get(k) for k in ("source", "language", "language_probability")}
                for t in (latest_run.tracks if latest_run else [])
            ],
            "speakers": n_speakers if cur_kind and cur_kind != "raw_asr" else None,
            "word_confidence": bool(raws) and raws[-1].id in with_words,
            "golden": golden.get(cid),
            "peak_memory_mb": latest_run.peak_memory_mb if latest_run else None,
            "threads": latest_run.threads if latest_run else None,
        }
        # Speed (10.17): how long each part took, numbers only.
        speed = {
            "audio_ms": audio_ms,
            "transcribe_ms": processing_ms,
            "recognition_ms": recognition_ms,
            "real_time_factor": transcription["real_time_factor"],
            "peak_memory_mb": transcription["peak_memory_mb"],
            "threads": transcription["threads"],
            "speakers_ms": run_of("diarize", "identify_speakers"),
            "screening_ms": run_of("screen"),
            "summary_ms": run_of("summarize", "evaluate_summary"),
            "action_points_ms": run_of("extract_actions", "follow_up"),
        }

        screening = {
            "pii_spans": sum(pii.get(cur, {}).values()) if cur else 0,
            "pii_by_kind": dict(pii.get(cur, {})) if cur else {},
            "instruction_flags": flags.get(cur, 0) if cur else 0,
        }

        # AI steps from the meeting's snapshots.
        steps: dict[str, dict[str, Any]] = {}
        claude_usd: float | None = None
        onprem_llm_ms = 0
        for purpose, provider, model, status, p_tok, c_tok, latency, cost in snaps.get(cid, []):
            step = step_of(purpose)
            s = steps.setdefault(
                step,
                {
                    "step": step,
                    "calls": 0,
                    "errors": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "latency_ms": 0,
                    "cost_usd": None,
                    "providers": set(),
                    "models": set(),
                },
            )
            s["calls"] += 1
            s["errors"] += status == SnapshotStatus.ERROR
            s["prompt_tokens"] += p_tok or 0
            s["completion_tokens"] += c_tok or 0
            s["latency_ms"] += latency or 0
            s["providers"].add(provider)
            s["models"].add(model)
            if cost is not None:
                s["cost_usd"] = (s["cost_usd"] or 0.0) + cost
                if is_cloud_llm(provider):
                    claude_usd = (claude_usd or 0.0) + cost
            if not is_cloud_llm(provider):
                onprem_llm_ms += latency or 0
        job_stage = {step: js for _, step, js in AI_STEPS}
        ai_steps = []
        for step in sorted(steps, key=lambda k: STEP_ORDER.index(k) if k in STEP_ORDER else 99):
            s = steps[step]
            js = job_stage.get(step)
            ai_steps.append(
                {
                    **s,
                    "providers": sorted(s["providers"]),
                    "models": sorted(s["models"]),
                    "avg_latency_ms": round(s["latency_ms"] / s["calls"]) if s["calls"] else None,
                    "cost_usd": round(s["cost_usd"], 4) if s["cost_usd"] is not None else None,
                    "cost_inr_estimate": rates.claude_inr(s["cost_usd"]),
                    "retries": retries.get(js, 0) if js else None,
                    "failed_jobs": failed_jobs.get(js, 0) if js else None,
                }
            )

        # Cost: every transcription of the meeting (re-transcriptions cost too).
        sarvam_seconds = sum(
            r.billed_seconds or 0.0 for r in conv_runs if r.provider in CLOUD_ASR_PROVIDERS
        )
        onprem_asr_ms = sum(
            r.recognition_ms or 0 for r in conv_runs if r.provider not in CLOUD_ASR_PROVIDERS
        )
        diarize_ms = sum(
            _ms(j.first_started_at, j.finished_at) or 0
            for j in conv_jobs
            if j.stage == "diarize" and j.status == JobStatus.SUCCEEDED
        )
        onprem_seconds = (onprem_asr_ms + diarize_ms + onprem_llm_ms) / 1000
        cost = cost_block(sarvam_seconds, claude_usd, onprem_seconds, rates)

        summary = summaries.get(cur) if cur else None
        v = verdicts.get(summary.id, Counter()) if summary else Counter()
        extraction = extractions.get(cur) if cur else None
        follow = followups.get(cur) if cur else None
        ap = ap_counts.get(cid, [0, 0, 0])
        quality = {
            "summary_items": sum(v.values()),
            "verdicts": {k: v.get(k, 0) for k in (*VERDICTS, "unchecked")},
            "pass_rate": summary.pass_rate if summary else None,
            "action_points": ap[0],
            "assignees": ap[1],
            "assignees_confirmed": ap[2],
            # Drop reasons are fixed phrases written by code, never meeting text.
            "extraction_dropped": drop_reasons(extraction.dropped if extraction else []),
            "follow_up_dropped": drop_reasons(follow.dropped if follow else []),
            "verifier_drops": sum(
                d.get("why") == VERIFIER_DROP
                for d in [
                    *(extraction.dropped if extraction else []),
                    *(follow.dropped if follow else []),
                ]
            ),  # fmt: skip
            "proposals": {
                k: proposals.get(cid, {}).get(k, 0) for k in ("pending", "confirmed", "rejected")
            },
            "edits": edits.get(cid, {}),
        }

        transcript_ready = next(
            (t.created_at for t in transcripts.get(cid, []) if t.id == cur), None
        )
        first_raw = raws[0].created_at if raws else None
        uploaded = conv.recording_completed_at
        summary_at = summary.created_at if summary else None
        actions_at = extraction.created_at if extraction else None
        timeline = {
            "upload_finished_at": _iso(uploaded),
            "raw_transcript_at": _iso(first_raw),
            "transcript_ready_at": _iso(transcript_ready),
            "summary_ready_at": _iso(summary_at),
            "action_points_ready_at": _iso(actions_at),
            "to_transcript_ms": _ms(uploaded, transcript_ready),
            "to_summary_ms": _ms(uploaded, summary_at),
            "to_action_points_ms": _ms(uploaded, actions_at),
        }

        out[cid] = {
            "conversation_id": str(cid),
            "meeting_type": conv.meeting_type.value,
            "created_at": _iso(conv.created_at),
            "audio": {
                "duration_ms": audio_ms,
                "tracks": audio_tracks,
                "size_bytes": sum(t.size_bytes for t in conv_tracks),
                "captures": sorted({t.capture or "unknown" for t in conv_tracks}),
            },
            "transcription": transcription,
            "screening": screening,
            "stages": stages,
            "speed": speed,
            "ai_steps": ai_steps,
            "cost": cost,
            "quality": quality,
            "timeline": timeline,
        }
    return out

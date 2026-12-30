"""Run again (plan 10.62): transcribe a meeting again with a chosen model, as a new
version next to the others; compare two versions; choose the current one, carrying
people's line corrections over.

Nothing is overwritten (rule 2). A run's raw version is diarized (its speakers take
the labels of the current version's voices they overlap most, so confirmed names stay
with the same voices) and then waits: the current version stays what it was until a
person chooses (`conversations.current_transcript_id`, read by
`conversations.versions.current_transcript_ids`). Choosing a version screens it, which
re-summarizes (once per version) and re-indexes it; the meeting's tracked action points
stay as they are (rewriting them as proposals is 10.63).
"""

import statistics
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from rapidfuzz import fuzz
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from smriti_backend.actions.models import ActionPoint
from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.auth.models import User
from smriti_backend.conversations.corrections import SegmentCorrection, correct
from smriti_backend.conversations.models import (
    TRANSCRIPT_PRECEDENCE,
    Conversation,
    Transcript,
    TranscriptKind,
    TranscriptSegment,
)
from smriti_backend.conversations.transcription_models import label
from smriti_backend.conversations.versions import current_raw_id, current_transcript
from smriti_backend.jobs import JobQueue
from smriti_backend.jobs.models import Job
from smriti_backend.jobs.states import JobStatus
from smriti_backend.metrics.models import TranscriptionRun
from smriti_backend.pii.service import redacted_texts
from smriti_backend.runs.models import PipelineRun

KIND_TRANSCRIBE = "transcribe"
# Stages that write or read the transcription of a meeting: a run waits for them.
TRANSCRIBE_STAGES = ("transcribe", "transcribe_indic", "ingest_transcription", "diarize")
# Stages that work on the current version: choosing another waits for them.
CURRENT_STAGES = (
    *TRANSCRIBE_STAGES,
    "screen",
    "summarize",
    "evaluate_summary",
    "extract_actions",
    "follow_up",
    "index",
    "identify_speakers",
    "measure_levels",
    "romanize",
    "transliterate",
)
# A line correction is carried to the new version's line that covers the same moment:
# at least this share of both lines overlaps in time.
CARRY_MIN_OVERLAP = 0.5
# Expected time: the median speed of the provider's last runs in the organization.
SPEED_SAMPLE = 20

DOWNSTREAM = [
    "Speakers are separated again for the new version; voices keep the names you "
    "confirmed where they overlap in time.",
    "The new version waits for you: compare it with the current one, then choose.",
    "When you choose it: PII screening, a summary of the new version (once), search, "
    "the Roman view and speaker suggestions follow.",
    "Action points stay as they are (rewriting them from a new version comes later).",
    "Your line corrections are offered for carry-over when you choose it.",
]


class RunError(ValueError):
    """A request that cannot be done now; `status` is the HTTP status to answer."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


# --- the transcription stage's side -------------------------------------------------


def raw_written(
    db: Session, conversation_id: uuid.UUID, transcript_id: uuid.UUID, run_id: uuid.UUID | None
) -> None:
    """Called in the transaction that writes a raw version. A run's version is linked
    to its run and waits; any other new version (more audio, a model chosen now)
    becomes current, as before 10.62."""
    meeting = db.get(Conversation, conversation_id)
    if meeting is None:
        return
    run = db.get(PipelineRun, run_id) if run_id else None
    if run is not None and run.conversation_id == conversation_id:
        run.result_transcript_id = transcript_id
        if meeting.current_transcript_id is None:
            meeting.current_transcript_id = run.base_transcript_id
        return
    if meeting.current_transcript_id is not None:
        record(
            db,
            actor_id=None,
            action=AuditAction.EDIT,
            resource_type="current_transcript",
            resource_id=conversation_id,
            details={
                "from": str(meeting.current_transcript_id),
                "to": None,
                "reason": "new_version",
                "transcript_id": str(transcript_id),
            },
        )
        meeting.current_transcript_id = None


# --- asking for a run ---------------------------------------------------------------


def audio_ms(db: Session, conversation_id: uuid.UUID) -> int | None:
    """Audio length of the meeting, from its newest measured transcription."""
    return db.scalar(
        select(TranscriptionRun.audio_ms)
        .join(Transcript, Transcript.id == TranscriptionRun.transcript_id)
        .where(TranscriptionRun.conversation_id == conversation_id, TranscriptionRun.audio_ms > 0)
        .order_by(Transcript.audio_parts.desc(), Transcript.created_at.desc())
        .limit(1)
    )


def expected_seconds(
    db: Session, organization_id: uuid.UUID, provider: str, audio: int | None
) -> int | None:
    """How long recognition took on this organization's recent meetings with that
    provider, scaled to this meeting's audio (median); None when unknown."""
    if not audio:
        return None
    rows = db.execute(
        select(TranscriptionRun.recognition_ms, TranscriptionRun.audio_ms)
        .where(
            TranscriptionRun.organization_id == organization_id,
            TranscriptionRun.provider == provider,
            TranscriptionRun.recognition_ms.is_not(None),
            TranscriptionRun.audio_ms > 0,
        )
        .order_by(TranscriptionRun.transcript_id.desc())
        .limit(SPEED_SAMPLE)
    ).all()
    factors = [r / a for r, a in rows if r and a]
    if not factors:
        return None
    return round(statistics.median(factors) * audio / 1000)


def busy(db: Session, conversation_id: uuid.UUID, stages: tuple[str, ...]) -> bool:
    return (
        db.scalar(
            select(Job.id)
            .where(
                Job.conversation_id == conversation_id,
                Job.stage.in_(stages),
                Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
            )
            .limit(1)
        )
        is not None
    )


def newest_raw(db: Session, conversation_id: uuid.UUID) -> uuid.UUID | None:
    return db.scalar(
        select(Transcript.id)
        .where(
            Transcript.conversation_id == conversation_id,
            Transcript.kind == TranscriptKind.RAW_ASR,
        )
        .order_by(Transcript.created_at.desc())
        .limit(1)
    )


def runs_in_last_hour(db: Session, user_id: uuid.UUID) -> int:
    since = datetime.now(UTC) - timedelta(hours=1)
    return (
        db.scalar(
            select(func.count())
            .select_from(PipelineRun)
            .where(PipelineRun.requested_by == user_id, PipelineRun.created_at >= since)
        )
        or 0
    )


def request_run(
    db: Session,
    queue: JobQueue,
    meeting: Conversation,
    user: User,
    provider: str,
    *,
    per_hour: int,
) -> PipelineRun:
    """Queue a transcription of the whole meeting with `provider` as a new version.
    The caller checked the model is available, audits and commits."""
    if meeting.recording_completed_at is None:
        raise RunError("the recording is not complete yet")
    # One request at a time per meeting (a double click is one run).
    db.execute(select(Conversation.id).where(Conversation.id == meeting.id).with_for_update())
    if busy(db, meeting.id, TRANSCRIBE_STAGES):
        raise RunError("a transcription is already queued or running for this meeting")
    if runs_in_last_hour(db, user.id) >= per_hour:
        raise RunError(f"at most {per_hour} runs an hour; try again later", status=429)
    replaces = newest_raw(db, meeting.id)
    base = current_raw_id(db, meeting.id)
    if replaces is None or base is None:
        raise RunError("no transcript yet: it is transcribed when the recording completes")
    newest, shown = db.get(Transcript, replaces), db.get(Transcript, base)
    unpinned = meeting.current_transcript_id is None
    if unpinned and newest and shown and newest.audio_parts > shown.audio_parts:
        # Audio was added and its speakers are not separated yet: keeping the version
        # without that audio would hide it (on 30-Dec, 126 minutes).
        base = newest.id
    if meeting.current_transcript_id is None:
        # The current version stays current until a person chooses another.
        meeting.current_transcript_id = base
    run = PipelineRun(
        conversation_id=meeting.id,
        kind=KIND_TRANSCRIBE,
        model=provider,
        requested_by=user.id,
        base_transcript_id=base,
    )
    db.add(run)
    db.flush()
    run.job_id = queue.enqueue(
        "transcribe",
        {
            "conversation_id": str(meeting.id),
            "replaces": str(replaces),
            "providers": [provider],
            "chosen_by": str(user.id),
            "run_id": str(run.id),
        },
        session=db,
    )
    return run


# --- versions -----------------------------------------------------------------------


@dataclass
class VersionInfo:
    raw_id: uuid.UUID
    # The version people read for it: its diarized version, else the raw one.
    transcript_id: uuid.UUID
    kind: str
    provider: str | None
    model_label: str
    model: str | None
    created_at: datetime
    fallback_reason: str | None
    lines: int
    speakers: int
    corrections: int
    has_summary: bool
    current: bool
    # ready | preparing (speakers being separated)
    state: str
    run_id: uuid.UUID | None = None
    requested_by: str | None = None
    requested_at: datetime | None = None


@dataclass
class PendingRun:
    run_id: uuid.UUID
    provider: str
    model_label: str
    requested_by: str | None
    requested_at: datetime
    # queued | running | waiting | failed | cancelled
    state: str
    error: str | None = None


@dataclass
class Versions:
    versions: list[VersionInfo] = field(default_factory=list)
    pending: list[PendingRun] = field(default_factory=list)


def best_version(db: Session, raw_id: uuid.UUID) -> Transcript | None:
    """The version people read for a raw version: its newest diarized one, else the
    raw itself (TRANSCRIPT_PRECEDENCE)."""
    rank = {kind: i for i, kind in enumerate(TRANSCRIPT_PRECEDENCE)}
    rows = db.scalars(
        select(Transcript).where(
            (Transcript.id == raw_id) | (Transcript.derived_from_id == raw_id),
            Transcript.kind.in_(TRANSCRIPT_PRECEDENCE),
        )
    ).all()
    if not rows:
        return None
    return sorted(rows, key=lambda t: (rank[t.kind], -t.created_at.timestamp()))[0]


def _names(db: Session, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = db.execute(select(User.id, User.display_name, User.username).where(User.id.in_(ids)))
    return {i: d or u for i, d, u in rows}


def _run_state(db: Session, run: PipelineRun) -> tuple[str, str | None]:
    job = db.scalars(
        select(Job)
        .where(
            Job.conversation_id == run.conversation_id,
            Job.payload["run_id"].astext == str(run.id),
        )
        .order_by(Job.created_at.desc())
        .limit(1)
    ).first()
    if job is None:
        return "queued", None
    if job.status == JobStatus.FAILED:
        # The error's type only (never meeting text).
        return "failed", (job.last_error or "").split(":", 1)[0][:80] or None
    if job.status == JobStatus.CANCELLED:
        return "cancelled", None
    if job.status == JobStatus.RUNNING:
        return "running", None
    if job.stage == "transcribe_indic":
        return "waiting", None  # for the Indic worker
    return "queued", None


def list_versions(db: Session, meeting: Conversation) -> Versions:
    out = Versions()
    current = current_transcript(db, meeting.id)
    current_raw = current_raw_id(db, meeting.id)
    raws = db.scalars(
        select(Transcript)
        .where(
            Transcript.conversation_id == meeting.id,
            Transcript.kind == TranscriptKind.RAW_ASR,
        )
        .order_by(Transcript.created_at.desc())
    ).all()
    runs = db.scalars(
        select(PipelineRun)
        .where(PipelineRun.conversation_id == meeting.id)
        .order_by(PipelineRun.created_at.desc())
    ).all()
    names = _names(db, {r.requested_by for r in runs if r.requested_by})
    run_of = {r.result_transcript_id: r for r in runs if r.result_transcript_id}
    from smriti_backend.summaries.models import Summary

    for raw in raws:
        best = best_version(db, raw.id)
        assert best is not None
        lineage = [raw.id, best.id]
        lines = db.scalar(select(func.count()).where(TranscriptSegment.transcript_id == best.id))
        speakers = db.scalar(
            select(func.count(func.distinct(TranscriptSegment.speaker_label))).where(
                TranscriptSegment.transcript_id == best.id,
                TranscriptSegment.speaker_label.is_not(None),
            )
        )
        corrections = db.scalar(
            select(func.count(func.distinct(SegmentCorrection.segment_id)))
            .join(Transcript, Transcript.id == SegmentCorrection.transcript_id)
            .where(Transcript.derived_from_id.in_(lineage))
        )
        has_summary = (
            db.scalar(select(Summary.id).where(Summary.transcript_id == best.id).limit(1))
            is not None
        )
        run = run_of.get(raw.id)
        out.versions.append(
            VersionInfo(
                raw_id=raw.id,
                transcript_id=best.id,
                kind=best.kind.value,
                provider=raw.provider,
                model_label=label(raw.provider),
                model=raw.model,
                created_at=raw.created_at,
                fallback_reason=raw.fallback_reason,
                lines=lines or 0,
                speakers=speakers or 0,
                corrections=corrections or 0,
                has_summary=has_summary,
                current=current is not None and raw.id == current_raw,
                state="ready" if best.kind != TranscriptKind.RAW_ASR else "preparing",
                run_id=run.id if run else None,
                requested_by=names.get(run.requested_by) if run and run.requested_by else None,
                requested_at=run.created_at if run else None,
            )
        )
    for run in runs:
        if run.result_transcript_id is not None:
            continue
        state, error = _run_state(db, run)
        out.pending.append(
            PendingRun(
                run_id=run.id,
                provider=run.model,
                model_label=label(run.model),
                requested_by=names.get(run.requested_by) if run.requested_by else None,
                requested_at=run.created_at,
                state=state,
                error=error,
            )
        )
    return out


def version_of(db: Session, meeting: Conversation, transcript_id: uuid.UUID) -> Transcript:
    """The version people read for any version id of this meeting (raw, diarized)."""
    t = db.get(Transcript, transcript_id)
    if t is None or t.conversation_id != meeting.id:
        raise RunError("version not found", status=404)
    if t.kind == TranscriptKind.CORRECTED and t.derived_from_id:
        t = db.get(Transcript, t.derived_from_id) or t
    root = t if t.kind == TranscriptKind.RAW_ASR else db.get(Transcript, t.derived_from_id)
    if root is None:
        raise RunError("version not found", status=404)
    best = best_version(db, root.id)
    assert best is not None
    return best


# --- compare ------------------------------------------------------------------------


@dataclass
class Line:
    segment_id: uuid.UUID
    source: str | None
    start_ms: int
    end_ms: int
    speaker: str | None
    text: str


@dataclass
class CompareRow:
    start_ms: int
    end_ms: int
    a: list[Line]
    b: list[Line]
    # 0..100: how alike the two texts of this moment are (100: the same words).
    similarity: int


def _lines(db: Session, version: Transcript) -> list[Line]:
    segments = db.scalars(
        select(TranscriptSegment)
        .where(TranscriptSegment.transcript_id == version.id)
        .order_by(TranscriptSegment.start_ms, TranscriptSegment.id)
    ).all()
    texts = redacted_texts(db, segments)  # the redacted view, corrections in place
    return [
        Line(
            s.id,
            s.source.value if s.source else None,
            s.start_ms,
            s.end_ms,
            s.speaker_label,
            texts.get(s.id, ""),
        )
        for s in segments
    ]


def align(a: list[Line], b: list[Line]) -> list[CompareRow]:
    """Group the two versions' lines into moments: lines that overlap in time (on any
    track) share a row, so the same speech is side by side."""
    tagged = sorted(
        [(x.start_ms, x.end_ms, 0, x) for x in a] + [(x.start_ms, x.end_ms, 1, x) for x in b],
        key=lambda t: (t[0], t[1], t[2]),
    )
    rows: list[CompareRow] = []
    for start, end, side, line in tagged:
        if rows and start < rows[-1].end_ms:
            row = rows[-1]
            row.end_ms = max(row.end_ms, end)
        else:
            row = CompareRow(start, end, [], [], 0)
            rows.append(row)
        (row.a if side == 0 else row.b).append(line)
    for row in rows:
        left = " ".join(x.text for x in row.a)
        right = " ".join(x.text for x in row.b)
        row.similarity = round(fuzz.ratio(left, right)) if left or right else 100
    return rows


@dataclass
class Comparison:
    a: Transcript
    b: Transcript
    rows: list[CompareRow]
    differing: int
    similarity: int


def compare(db: Session, meeting: Conversation, a_id: uuid.UUID, b_id: uuid.UUID) -> Comparison:
    a = version_of(db, meeting, a_id)
    b = version_of(db, meeting, b_id)
    rows = align(_lines(db, a), _lines(db, b))
    weights = [max(1, r.end_ms - r.start_ms) for r in rows]
    overall = (
        round(sum(r.similarity * w for r, w in zip(rows, weights, strict=True)) / sum(weights))
        if rows
        else 100
    )
    return Comparison(a, b, rows, sum(1 for r in rows if r.similarity < 100), overall)


# --- carrying corrections over ------------------------------------------------------


@dataclass
class CarryItem:
    # The corrected line of the current version.
    segment_id: uuid.UUID
    start_ms: int
    end_ms: int
    source: str | None
    corrected: str
    # The new version's line it goes to, and that line's text now (redacted).
    target_segment_id: uuid.UUID | None
    target_text: str | None
    reason: str | None = None


def _overlap(a0: int, a1: int, b0: int, b1: int) -> int:
    return max(0, min(a1, b1) - max(a0, b0))


def carry_plan(db: Session, meeting: Conversation, target: Transcript) -> list[CarryItem]:
    """The current version's corrected lines and where each would go in `target`: the
    one line on the same track covering the same moment, else none (with the reason).
    Texts are the redacted view (shown to the person choosing)."""
    current = current_transcript(db, meeting.id)
    if current is None or current.id == target.id:
        return []
    corrected = db.execute(
        select(SegmentCorrection.segment_id)
        .join(Transcript, Transcript.id == SegmentCorrection.transcript_id)
        .where(Transcript.derived_from_id == current.id)
        .distinct()
    ).scalars()
    lines = db.scalars(
        select(TranscriptSegment)
        .where(TranscriptSegment.id.in_(list(corrected)))
        .order_by(TranscriptSegment.start_ms)
    ).all()
    if not lines:
        return []
    shown = redacted_texts(db, lines)
    targets = db.scalars(
        select(TranscriptSegment).where(TranscriptSegment.transcript_id == target.id)
    ).all()
    by_source: dict[object, list[TranscriptSegment]] = defaultdict(list)
    for t in targets:
        by_source[t.source].append(t)
    target_shown = redacted_texts(db, targets)
    out = []
    for line in lines:
        span = max(1, line.end_ms - line.start_ms)
        matches = []
        for t in by_source.get(line.source, []):
            ms = _overlap(line.start_ms, line.end_ms, t.start_ms, t.end_ms)
            if ms <= 0:
                continue
            if ms / span >= CARRY_MIN_OVERLAP and ms / max(1, t.end_ms - t.start_ms) >= (
                CARRY_MIN_OVERLAP
            ):
                matches.append(t)
        item = CarryItem(
            segment_id=line.id,
            start_ms=line.start_ms,
            end_ms=line.end_ms,
            source=line.source.value if line.source else None,
            corrected=shown.get(line.id, ""),
            target_segment_id=None,
            target_text=None,
        )
        if len(matches) == 1:
            item.target_segment_id = matches[0].id
            item.target_text = target_shown.get(matches[0].id)
        else:
            item.reason = (
                "The new version has no line at this moment"
                if not matches
                else "The new version splits this moment differently"
            )
        out.append(item)
    return out


def choose(
    db: Session,
    queue: JobQueue,
    meeting: Conversation,
    user: User,
    target: Transcript,
    carry: set[uuid.UUID],
) -> dict:
    """Make `target`'s transcription current, carrying the chosen corrections, and
    queue what follows. The caller audits and commits. Returns counts for the audit."""
    if target.kind == TranscriptKind.RAW_ASR:
        raise RunError("this version is still being prepared (speakers); try again shortly")
    current = current_transcript(db, meeting.id)
    if current is not None and current.id == target.id:
        raise RunError("this version is already the current one")
    db.execute(select(Conversation.id).where(Conversation.id == meeting.id).with_for_update())
    if busy(db, meeting.id, CURRENT_STAGES):
        raise RunError("the meeting is being processed; choose again when it has finished")
    plan = carry_plan(db, meeting, target) if carry else []
    from smriti_backend.conversations.corrections import current_text

    carried = 0
    for item in plan:
        if item.segment_id not in carry or item.target_segment_id is None:
            continue
        source = db.get(TranscriptSegment, item.segment_id)
        line = db.get(TranscriptSegment, item.target_segment_id)
        if source is None or line is None:
            continue
        if correct(db, line, current_text(db, source), user.id) is not None:
            carried += 1
    root = target.derived_from_id or target.id
    before = current_raw_id(db, meeting.id)
    meeting.current_transcript_id = root
    has_actions = (
        db.scalar(
            select(ActionPoint.id).where(ActionPoint.origin_conversation_id == meeting.id).limit(1)
        )
        is not None
    )
    payload = {"conversation_id": str(meeting.id)}
    queue.enqueue("screen", {**payload, "keep_actions": has_actions}, session=db)
    queue.enqueue("measure_levels", payload, session=db)
    queue.enqueue("identify_speakers", payload, session=db)
    return {
        "from": str(before) if before else None,
        "to": str(root),
        "transcript_id": str(target.id),
        "carried": carried,
        "asked_to_carry": len(carry),
        "action_points_kept": has_actions,
    }

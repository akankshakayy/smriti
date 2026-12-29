"""Weekly recalibration of the suggestion threshold (plan 10.38), per organization.

Examples come from every speaker people settled: for each meeting, speaker and the
person a matching run put first (`speaker_match_results`, newest per triple), the
truth is
- correct: the speaker's confirmed name is that person;
- wrong: another name was confirmed, the suggestion of that person was rejected, or
  the speaker was marked unknown.
Unsettled speakers are left out. Scores of runs that compared with the whole
organization (no attendees, 10.30) are taken down by the stricter bar's offset, so one
threshold covers both scopes.

`calibrate` picks the LOWEST threshold (between VOICE_CALIBRATION_MIN_THRESHOLD and
_MAX_THRESHOLD, in steps of 0.01) from which every higher threshold keeps precision
(right suggestions / suggestions, with the margin rule) at or above
VOICE_TARGET_PRECISION, and reports the coverage it gives: speakers named as an
enrolled person who would have been suggested correctly. With fewer than
VOICE_CALIBRATION_MIN_EXAMPLES examples nothing changes. The consistency check is
not replayed (it only takes suggestions away), so precision is if anything
understated and coverage overstated.

The newest applied `voice_calibrations` row is the organization's threshold
(`current_threshold`, used by `matching.rules_for`). Numbers only; audited; the
worker queues it once per ISO week (`ensure_weekly_job`).
"""

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import String, cast, select
from sqlalchemy.orm import Session

from smriti_backend.audit.logger import record
from smriti_backend.audit.models import AuditAction
from smriti_backend.conversations.models import SpeakerName
from smriti_backend.jobs import Job, JobQueue
from smriti_backend.orgs.models import Organization
from smriti_backend.settings import Settings
from smriti_backend.speaker_id.models import (
    SpeakerEdit,
    SpeakerEditKind,
    SpeakerMatchResult,
    SpeakerSuggestion,
    SuggestionStatus,
    VoiceCalibration,
    VoiceProfile,
)

logger = logging.getLogger(__name__)

STAGE = "recalibrate_voice"
ORGANIZATION_SCOPE = "organization"
NOT_ENOUGH = "not_enough_examples"
NOT_REACHED = "target_not_reached"
OK = "ok"


@dataclass(frozen=True)
class Example:
    speaker: tuple[uuid.UUID, str]  # (meeting, label)
    score: float  # on the attendees' scale
    gap: float  # best - second best (inf when nobody else)
    correct: bool
    # The speaker is someone enrolled: would count for coverage.
    coverable: bool


def week_of(day: date) -> str:
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def current_threshold(db: Session, organization_id: uuid.UUID, settings: Settings) -> float:
    row = db.scalars(
        select(VoiceCalibration.threshold)
        .where(
            VoiceCalibration.organization_id == organization_id,
            VoiceCalibration.applied.is_(True),
            VoiceCalibration.model == settings.voice_model_name,
        )
        .order_by(VoiceCalibration.created_at.desc())
    ).first()
    return float(row) if row is not None else settings.speaker_match_threshold


def scope_offset(settings: Settings) -> float:
    return max(
        0.0, settings.speaker_match_threshold_no_attendees - settings.speaker_match_threshold
    )


def examples(db: Session, organization_id: uuid.UUID, settings: Settings) -> list[Example]:
    newest: dict[tuple[uuid.UUID, str, uuid.UUID], SpeakerMatchResult] = {}
    for r in db.scalars(
        select(SpeakerMatchResult)
        .where(
            SpeakerMatchResult.organization_id == organization_id,
            SpeakerMatchResult.best_user_id.is_not(None),
            SpeakerMatchResult.best_score.is_not(None),
            SpeakerMatchResult.model == settings.voice_model_name,
        )
        .order_by(SpeakerMatchResult.created_at)
    ):
        newest[(r.conversation_id, r.speaker_label, r.best_user_id)] = r  # type: ignore[index]
    if not newest:
        return []
    meetings = {k[0] for k in newest}
    names = {
        (n.conversation_id, n.speaker_label): n.user_id
        for n in db.scalars(select(SpeakerName).where(SpeakerName.conversation_id.in_(meetings)))
    }
    last_edit: dict[tuple[uuid.UUID, str], SpeakerEditKind] = {}
    for conv, label, kind in db.execute(
        select(SpeakerEdit.conversation_id, SpeakerEdit.speaker_label, SpeakerEdit.kind)
        .where(SpeakerEdit.conversation_id.in_(meetings))
        .order_by(SpeakerEdit.created_at)
    ):
        last_edit[(conv, label)] = kind
    rejected = {
        (s.conversation_id, s.speaker_label, s.user_id)
        for s in db.scalars(
            select(SpeakerSuggestion).where(
                SpeakerSuggestion.conversation_id.in_(meetings),
                SpeakerSuggestion.status == SuggestionStatus.REJECTED,
            )
        )
    }
    enrolled = set(db.scalars(select(VoiceProfile.user_id)))
    offset = scope_offset(settings)
    out: list[Example] = []
    for (conv, label, best), r in newest.items():
        speaker = (conv, label)
        if speaker in names:
            truth = names[speaker]
            correct = truth == best
            coverable = truth is not None and truth in enrolled
        elif (
            last_edit.get(speaker) in (SpeakerEditKind.UNKNOWN, SpeakerEditKind.NOT_ENROLLED)
            or (conv, label, best) in rejected
        ):  # unknown, or a person who has no voiceprint (10.43): any name was wrong
            correct, coverable = False, False
        else:
            continue  # not settled
        score = float(r.best_score)  # type: ignore[arg-type]
        if r.scope == ORGANIZATION_SCOPE:
            score -= offset
        gap = score - float(r.second_score) if r.second_score is not None else float("inf")
        if r.scope == ORGANIZATION_SCOPE and r.second_score is not None:
            gap += offset  # both scores were on the same scale
        out.append(Example(speaker, score, gap, correct, coverable))
    return out


@dataclass(frozen=True)
class Measure:
    suggested: int
    correct: int
    precision: float | None
    coverage: float | None


def measure(items: list[Example], threshold: float, margin: float) -> Measure:
    chosen = [e for e in items if e.score >= threshold - 1e-9 and e.gap >= margin - 1e-9]
    right = [e for e in chosen if e.correct]
    coverable = {e.speaker for e in items if e.coverable}
    covered = {e.speaker for e in right} & coverable
    return Measure(
        suggested=len(chosen),
        correct=len(right),
        precision=round(len(right) / len(chosen), 4) if chosen else None,
        coverage=round(len(covered) / len(coverable), 4) if coverable else None,
    )


@dataclass(frozen=True)
class Calibration:
    threshold: float
    applied: bool
    note: str
    after: Measure
    before: Measure


def calibrate(items: list[Example], before: float, settings: Settings) -> Calibration:
    margin, target = settings.speaker_match_margin, settings.voice_target_precision
    was = measure(items, before, margin)
    if len(items) < settings.voice_calibration_min_examples:
        return Calibration(before, False, NOT_ENOUGH, was, was)
    lo = round(settings.voice_calibration_min_threshold, 2)
    hi = round(settings.voice_calibration_max_threshold, 2)
    grid = [round(lo + i / 100, 2) for i in range(int(round((hi - lo) * 100)) + 1)]
    chosen: float | None = None
    for t in reversed(grid):  # from the top: stop at the first threshold that fails
        p = measure(items, t, margin).precision
        if p is not None and p < target:
            break
        chosen = t
    if chosen is None:
        return Calibration(hi, True, NOT_REACHED, measure(items, hi, margin), was)
    return Calibration(chosen, True, OK, measure(items, chosen, margin), was)


def run_calibration(
    db: Session, organization_id: uuid.UUID, settings: Settings, week: str
) -> VoiceCalibration:
    before = current_threshold(db, organization_id, settings)
    items = examples(db, organization_id, settings)
    result = calibrate(items, before, settings)
    row = VoiceCalibration(
        organization_id=organization_id,
        week=week,
        model=settings.voice_model_name,
        examples=len(items),
        correct=sum(e.correct for e in items),
        threshold_before=before,
        threshold=result.threshold,
        margin=settings.speaker_match_margin,
        target_precision=settings.voice_target_precision,
        precision=result.after.precision,
        coverage=result.after.coverage,
        precision_before=result.before.precision,
        coverage_before=result.before.coverage,
        applied=result.applied,
        note=result.note,
    )
    db.add(row)
    db.flush()
    numbers = {
        "week": week,
        "examples": row.examples,
        "correct": row.correct,
        "threshold_before": row.threshold_before,
        "threshold": row.threshold,
        "precision": row.precision,
        "coverage": row.coverage,
        "precision_before": row.precision_before,
        "coverage_before": row.coverage_before,
        "applied": row.applied,
        "note": row.note,
    }
    record(
        db,
        actor_id=None,
        action=AuditAction.EDIT if row.applied else AuditAction.CREATE,
        resource_type="voice_calibration",
        resource_id=row.id,
        details={**numbers, "organization_id": str(organization_id)},
    )
    logger.info("VOICE CALIBRATION %s", json.dumps(numbers, sort_keys=True))
    return row


def recalibrate_all(db: Session, settings: Settings, week: str) -> list[VoiceCalibration]:
    """Every organization that has someone enrolled; once per week each."""
    done = set(
        db.scalars(select(VoiceCalibration.organization_id).where(VoiceCalibration.week == week))
    )
    orgs = db.scalars(
        select(Organization.id).where(
            Organization.id.in_(select(VoiceProfile.organization_id).distinct())
        )
    )
    return [run_calibration(db, org, settings, week) for org in orgs if org not in done]


def ensure_weekly_job(db: Session, queue: JobQueue, today: date) -> bool:
    """Queue this ISO week's recalibration unless one exists (the caller commits)."""
    week = week_of(today)
    exists = db.scalars(
        select(Job.id).where(Job.stage == STAGE, cast(Job.payload["week"].astext, String) == week)
    ).first()
    if exists:
        return False
    queue.enqueue(STAGE, {"week": week}, session=db)
    return True

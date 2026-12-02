"""How good the speaker suggestions are (plan 10.15), from people's confirmations.

Numbers only (no names, no scores of people). A suggestion is judged when a person
settles it: accepted, or the speaker named as that same user = correct; rejected,
named as someone else, or marked unknown = wrong. `missed`: a speaker people named as
an ENROLLED attendee although no suggestion was made. Days in LOCAL_TIMEZONE, by when
a suggestion was settled.

- accuracy = correct / judged
- false-suggestion rate = wrong / judged
"""

import uuid
from collections import defaultdict
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.speaker_id.models import (
    SpeakerEdit,
    SpeakerSuggestion,
    SuggestionOutcome,
)


def _rates(correct: int, wrong: int) -> dict[str, float | None]:
    judged = correct + wrong
    return {
        "accuracy": round(correct / judged, 4) if judged else None,
        "false_suggestion_rate": round(wrong / judged, 4) if judged else None,
    }


def suggestion_quality(
    db: Session, lo: datetime, hi: datetime, tz: ZoneInfo, organization_id: uuid.UUID
) -> dict[str, Any]:
    """Totals and a daily series for one organization's suggestions made / settled in
    [lo, hi) (plan 22.1: never another organization's)."""
    created = db.execute(
        select(SpeakerSuggestion.created_at).where(
            SpeakerSuggestion.organization_id == organization_id,
            SpeakerSuggestion.created_at >= lo,
            SpeakerSuggestion.created_at < hi,
        )
    ).all()
    settled = db.execute(
        select(
            SpeakerSuggestion.decided_at, SpeakerSuggestion.outcome, SpeakerSuggestion.score
        ).where(
            SpeakerSuggestion.organization_id == organization_id,
            SpeakerSuggestion.outcome.is_not(None),
            SpeakerSuggestion.decided_at >= lo,
            SpeakerSuggestion.decided_at < hi,
        )
    ).all()
    missed = [
        at
        for at, details in db.execute(
            select(SpeakerEdit.created_at, SpeakerEdit.details).where(
                SpeakerEdit.organization_id == organization_id,
                SpeakerEdit.created_at >= lo,
                SpeakerEdit.created_at < hi,
            )
        )
        if (details or {}).get("missed_enrolled")
    ]
    days: dict[date, dict[str, int]] = defaultdict(
        lambda: {"suggested": 0, "correct": 0, "wrong": 0, "missed": 0}
    )
    for (at,) in created:
        days[at.astimezone(tz).date()]["suggested"] += 1
    scores = {SuggestionOutcome.CORRECT: [], SuggestionOutcome.WRONG: []}
    for at, outcome, score in settled:
        key = "correct" if outcome == SuggestionOutcome.CORRECT else "wrong"
        days[at.astimezone(tz).date()][key] += 1
        scores[outcome].append(score)
    for at in missed:
        days[at.astimezone(tz).date()]["missed"] += 1
    correct = sum(d["correct"] for d in days.values())
    wrong = sum(d["wrong"] for d in days.values())

    def mean(values: list[float]) -> float | None:
        return round(sum(values) / len(values), 4) if values else None

    return {
        "note": "from people's confirmations: correct = accepted or named as the "
        "suggested person; wrong = rejected, named otherwise or marked unknown",
        "suggested": len(created),
        "judged": correct + wrong,
        "correct": correct,
        "wrong": wrong,
        "missed": len(missed),
        **_rates(correct, wrong),
        # Where the threshold sits relative to right and wrong suggestions.
        "mean_score_correct": mean(scores[SuggestionOutcome.CORRECT]),
        "mean_score_wrong": mean(scores[SuggestionOutcome.WRONG]),
        "days": [
            {"day": d.isoformat(), **v, **_rates(v["correct"], v["wrong"])}
            for d, v in sorted(days.items())
        ],
    }

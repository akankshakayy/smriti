"""Negative examples (plan 10.38): a suggestion people said was wrong makes the bar
higher next time, for that person or that pair of people only.

- Someone else was named (`actual_user_id` known): the MARGIN for that pair widens to
  the gap they had (wrong score - actual person's score, when the actual person was
  the runner-up) plus VOICE_NEGATIVE_STEP, and by another step for every further
  mistake between them; at most VOICE_NEGATIVE_MAX_MARGIN.
- Rejected or marked unknown (nobody named): the suggested person's THRESHOLD rises
  to the wrong score plus a step (at most VOICE_NEGATIVE_MAX_THRESHOLD).

Only within the meeting's organization. Recorded by the speaker editor (owners and
editors only); user ids and scores only.
"""

import uuid
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.settings import Settings
from smriti_backend.speaker_id.models import (
    NegativeKind,
    SpeakerMatchResult,
    SpeakerNegativeExample,
    SpeakerSuggestion,
)


def record_negative(
    db: Session,
    suggestion: SpeakerSuggestion,
    kind: NegativeKind,
    actual_user_id: uuid.UUID | None,
    actor_id: uuid.UUID | None,
) -> SpeakerNegativeExample | None:
    """One negative example per wrong suggestion (the caller commits)."""
    if actual_user_id == suggestion.user_id:
        return None
    exists = db.scalars(
        select(SpeakerNegativeExample.id).where(
            SpeakerNegativeExample.suggestion_id == suggestion.id
        )
    ).first()
    if exists is not None:
        return None
    actual_score = None
    if actual_user_id is not None:
        result = db.scalars(
            select(SpeakerMatchResult)
            .where(
                SpeakerMatchResult.conversation_id == suggestion.conversation_id,
                SpeakerMatchResult.speaker_label == suggestion.speaker_label,
                SpeakerMatchResult.best_user_id == suggestion.user_id,
            )
            .order_by(SpeakerMatchResult.created_at.desc())
        ).first()
        if result is not None and result.second_user_id == actual_user_id:
            actual_score = result.second_score
    row = SpeakerNegativeExample(
        conversation_id=suggestion.conversation_id,
        suggestion_id=suggestion.id,
        speaker_label=suggestion.speaker_label,
        kind=kind.value,
        suggested_user_id=suggestion.user_id,
        score=suggestion.score,
        actual_user_id=actual_user_id,
        actual_score=actual_score,
        created_by=actor_id,
    )
    db.add(row)
    db.flush()
    return row


def learned_bars(
    db: Session, organization_id: uuid.UUID, settings: Settings
) -> tuple[dict[uuid.UUID, float], dict[frozenset[uuid.UUID], float]]:
    """(threshold per person, margin per pair) learned from the organization's
    negative examples; only bars stricter than the defaults matter (`Rules`)."""
    step = settings.voice_negative_step
    thresholds: dict[uuid.UUID, float] = {}
    pairs: dict[frozenset[uuid.UUID], list[float]] = defaultdict(list)
    for row in db.scalars(
        select(SpeakerNegativeExample)
        .join(SpeakerSuggestion, SpeakerSuggestion.id == SpeakerNegativeExample.suggestion_id)
        .where(
            SpeakerNegativeExample.organization_id == organization_id,
            # Another voice model's scores say nothing about this one's (10.73).
            SpeakerSuggestion.model == settings.voice_model_name,
        )
    ):
        if row.actual_user_id is None:
            bar = min(settings.voice_negative_max_threshold, row.score + step)
            thresholds[row.suggested_user_id] = max(thresholds.get(row.suggested_user_id, 0), bar)
            continue
        gap = row.score - row.actual_score if row.actual_score is not None else 0.0
        pairs[frozenset((row.suggested_user_id, row.actual_user_id))].append(
            max(settings.speaker_match_margin, gap) + step
        )
    margins = {
        pair: min(settings.voice_negative_max_margin, max(bars) + step * (len(bars) - 1))
        for pair, bars in pairs.items()
    }
    return thresholds, margins

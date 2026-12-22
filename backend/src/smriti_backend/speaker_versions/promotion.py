"""When joint speaker naming (10.68) becomes the production default.

Only when BOTH:
- `SPEAKER_JOINT_DEFAULT=true` (a person decided to switch), and
- the newest answer-key score of a joint speaker version in the organization
  (`answer_key_scores`, kind `speaker_version`, method `joint`) named someone and has at
  most `SPEAKER_JOINT_MAX_WRONG_RATE` (2%) of its named speech wrong.

Until then joint naming stays an option on the Speakers tab and the current per-speaker
matching makes the suggestions. Numbers only."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.answer_key.models import AnswerKeyScore
from smriti_backend.settings import Settings

KIND = "speaker_version"


def newest_joint_score(db: Session, organization_id: uuid.UUID) -> AnswerKeyScore | None:
    for row in db.scalars(
        select(AnswerKeyScore)
        .where(AnswerKeyScore.organization_id == organization_id, AnswerKeyScore.kind == KIND)
        .order_by(AnswerKeyScore.created_at.desc())
        .limit(50)
    ):
        if (row.result or {}).get("method") == "joint":
            return row
    return None


def joint_default(
    db: Session, organization_id: uuid.UUID, settings: Settings
) -> tuple[bool, dict[str, Any]]:
    """(allowed, why) — `why` holds numbers and states only."""
    if not settings.speaker_joint_default:
        return False, {"enabled": False}
    row = newest_joint_score(db, organization_id)
    if row is None:
        return False, {"enabled": True, "gate": "no answer-key score of a joint version yet"}
    r = row.result
    named = float(r.get("named_seconds") or 0)
    rate = float(r.get("wrong_rate") or 0)
    bar = settings.speaker_joint_max_wrong_rate
    if named <= 0:
        return False, {"enabled": True, "gate": "the scored version named nobody"}
    if rate > bar:
        return False, {"enabled": True, "gate": "too many wrong names", "wrong_rate": rate,
                       "max": bar}  # fmt: skip
    return True, {"enabled": True, "gate": "passed", "wrong_rate": rate, "max": bar,
                  "named_seconds": named}  # fmt: skip

"""No anonymous speaker labels in generated text (plan 10.67).

Summaries and action points say what was discussed and decided, not who said it,
unless the person is certain: named in the speech itself, or a speaker whose name a
person confirmed. "Speaker 2" (or a name Smriti only suggested) never appears.

- `ANONYMOUS`: "Speaker 2", "speaker-3", "स्पीकर 2" and the like.
- `is_anonymous(value)`: the whole value is such a label (an owner field).
- `neutral(text)`: the text with every such label replaced by "a participant" (the
  last guard for summaries written before the rule, and for model slips).
- `suggested_only_names(db, conversation_id)`: names Smriti suggested for a speaker
  of the meeting that no person confirmed (the evaluator refuses them unless said).
"""

import re
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

ANONYMOUS = re.compile(
    r"\b(?:speaker|spkr|voice)\s*[-#]?\s*\d+\b|स्पीकर\s*\d+|वक्ता\s*\d+", re.IGNORECASE
)
TO_BE_CONFIRMED = "to be confirmed"


def names_anonymous(text: str | None) -> bool:
    return bool(text and ANONYMOUS.search(text))


def is_anonymous(value: str | None) -> bool:
    """An owner that is only a speaker label (or "Me"/"unknown speaker")."""
    if not value:
        return False
    v = " ".join(value.split())
    return bool(ANONYMOUS.fullmatch(v)) or v.casefold() in {"me", "unknown speaker"}


def neutral(text: str) -> str:
    """Replace anonymous labels by "a participant" ("A participant" at the start)."""
    if not names_anonymous(text):
        return text
    out = ANONYMOUS.sub("a participant", text)
    # "a participant's" reads fine; fix a capital at the start of the text.
    return out[:1].upper() + out[1:] if out.startswith("a participant") else out


def suggested_only_names(db: Session, conversation_id: uuid.UUID) -> set[str]:
    """Display names of people Smriti suggested for a speaker of this meeting while
    nobody confirmed that person for it (pending or rejected suggestions)."""
    from smriti_backend.auth.models import User
    from smriti_backend.conversations.models import SpeakerName
    from smriti_backend.speaker_id.models import SpeakerSuggestion

    confirmed = {
        n.casefold()
        for n in db.scalars(
            select(SpeakerName.display_name).where(SpeakerName.conversation_id == conversation_id)
        )
        if n
    }
    names: set[str] = set()
    for display, username in db.execute(
        select(User.display_name, User.username)
        .join(SpeakerSuggestion, SpeakerSuggestion.user_id == User.id)
        .where(SpeakerSuggestion.conversation_id == conversation_id)
    ):
        name = (display or username or "").strip()
        if name and name.casefold() not in confirmed:
            names.add(name)
    return names


def mentions_name(text: str, name: str) -> bool:
    """`name` (or its first name, when it has several words) appears as a word."""
    parts = [name, *name.split()[:1]] if " " in name else [name]
    return any(
        re.search(rf"(?<!\w){re.escape(p)}(?!\w)", text, re.IGNORECASE) for p in parts if len(p) > 2
    )

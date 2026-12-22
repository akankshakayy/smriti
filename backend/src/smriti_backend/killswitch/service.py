"""Reading and flipping the global AI switch. On (no row) by default."""

from sqlalchemy.orm import Session

from smriti_backend.auth.models import User
from smriti_backend.killswitch.models import AI_ENABLED, AppSetting

# Pipeline stages that call the LLM or the embedding model: the worker leaves
# them waiting (not failed) while AI is switched off.
AI_STAGES = frozenset(
    {
        "summarize",
        "evaluate_summary",
        "index",
        "answer_question",
        "assistant_reply",
        "extract_actions",
        "follow_up",
        "llm_compare",
        "prompt_compare",
        "translate_transcript",
    }
)


def ai_enabled(db: Session) -> bool:
    row = db.get(AppSetting, AI_ENABLED)
    return True if row is None else bool(row.value)


def ai_setting(db: Session) -> AppSetting | None:
    return db.get(AppSetting, AI_ENABLED)


def set_ai_enabled(db: Session, admin: User, enabled: bool, reason: str) -> AppSetting:
    """The caller audits and commits."""
    row = db.get(AppSetting, AI_ENABLED, with_for_update=True)
    if row is None:
        row = AppSetting(key=AI_ENABLED, value=enabled, updated_by=admin.id, reason=reason)
        db.add(row)
    else:
        row.value, row.updated_by, row.reason = enabled, admin.id, reason
    db.flush()
    return row

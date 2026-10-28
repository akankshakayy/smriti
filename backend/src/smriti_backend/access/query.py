"""The single place that decides which conversations a user may see.

Every query touching conversations or anything that belongs to one (segments,
summaries, embeddings, ...) MUST go through `restrict_to_accessible`, so access
control is applied in SQL before any row is retrieved (CLAUDE.md rule 4).

    stmt = select(TranscriptSegment)
    stmt = restrict_to_accessible(stmt, user, TranscriptSegment.conversation_id)

Who can access what:
- owner: everything about their own conversations
- shared users: what their grant's level allows (viewer or editor)
- admins: can view every conversation, but cannot edit or share ones they
  neither own nor were granted (those still need ownership or a share)
"""

from typing import Any, TypeVar

from sqlalchemy import Select, select, union
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.selectable import CompoundSelect

from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.auth.models import Role, User
from smriti_backend.conversations.models import Conversation

S = TypeVar("S", bound=Select[Any])


def accessible_conversation_ids(
    user: User, level: AccessLevel = AccessLevel.VIEWER
) -> Select[Any] | CompoundSelect:
    """SQL selecting the ids of conversations `user` can access at `level` or above."""
    if user.role == Role.ADMIN and level == AccessLevel.VIEWER:
        return select(Conversation.id)
    owned = select(Conversation.id).where(Conversation.owner_id == user.id)
    if level == AccessLevel.OWNER:
        return owned
    shared = select(ConversationAccess.conversation_id).where(
        ConversationAccess.user_id == user.id,
        ConversationAccess.level.in_(level.at_least()),
    )
    return union(owned, shared)


def restrict_to_accessible(
    stmt: S,
    user: User,
    conversation_id_column: InstrumentedAttribute[Any],
    level: AccessLevel = AccessLevel.VIEWER,
) -> S:
    """Filter `stmt` to rows whose conversation `user` can access at `level` or above.

    `conversation_id_column` is the column linking each row to its conversation,
    e.g. Conversation.id or TranscriptSegment.conversation_id.
    """
    return stmt.where(conversation_id_column.in_(accessible_conversation_ids(user, level)))

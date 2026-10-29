"""The single place that decides which conversations a user may see.

Every query touching conversations or anything that belongs to one (segments,
summaries, embeddings, ...) MUST go through `restrict_to_accessible`, so access
control is applied in SQL before any row is retrieved (CLAUDE.md rule 4).

    stmt = select(TranscriptSegment)
    stmt = restrict_to_accessible(stmt, user, TranscriptSegment.conversation_id)

Who can access what:
- owner: everything about their own conversations
- shared users: what their grant's level allows (viewer or editor)
- admins: can view and edit every conversation, but cannot share ones they
  do not own (sharing stays with the owner)
"""

from typing import Any, TypeVar

from sqlalchemy import Select, select, union
from sqlalchemy.orm import InstrumentedAttribute, Session
from sqlalchemy.sql.selectable import CompoundSelect

from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.auth.models import Role, User
from smriti_backend.conversations.models import Conversation

S = TypeVar("S", bound=Select[Any])


def accessible_conversation_ids(
    user: User, level: AccessLevel = AccessLevel.VIEWER
) -> Select[Any] | CompoundSelect:
    """SQL selecting the ids of conversations `user` can access at `level` or above."""
    if user.role == Role.ADMIN and level != AccessLevel.OWNER:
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


def access_level(db: Session, user: User, conversation: Conversation) -> AccessLevel | None:
    """The level `user` has on `conversation` (for showing what they may do; enforcement
    stays in `restrict_to_accessible`)."""
    if conversation.owner_id == user.id:
        return AccessLevel.OWNER
    grant = db.scalar(
        select(ConversationAccess.level).where(
            ConversationAccess.conversation_id == conversation.id,
            ConversationAccess.user_id == user.id,
        )
    )
    if user.role == Role.ADMIN and (grant is None or grant.rank < AccessLevel.EDITOR.rank):
        return AccessLevel.EDITOR
    return grant

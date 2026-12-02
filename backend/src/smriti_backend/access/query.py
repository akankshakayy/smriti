"""The single place that decides which conversations a user may see.

Every query touching conversations or anything that belongs to one (segments,
summaries, embeddings, ...) MUST go through `restrict_to_accessible`, so access
control is applied in SQL before any row is retrieved (CLAUDE.md rule 4).

    stmt = select(TranscriptSegment)
    stmt = restrict_to_accessible(stmt, user, TranscriptSegment.conversation_id)

Organizations (plan 22.1): every result is limited to the user's own organization,
whatever the grants say (the database also refuses a share or grant across
organizations), so no query built on these helpers can cross organizations.

Who can access what:
- owner: everything about their own conversations
- shared users: what their grant's level allows (viewer or editor)
- admins: nothing more by default (their rights are users, roles, tools,
  settings and the admin API). With an active break-glass grant
  (`access.models.BreakGlassGrant`: one conversation, a written reason, a time
  limit) an admin may view, never edit or share, that conversation. Expiry is
  checked against the database clock in this query, so it needs no job.
"""

from typing import Any, TypeVar

from sqlalchemy import Select, func, select, union
from sqlalchemy.orm import InstrumentedAttribute, Session
from sqlalchemy.sql.selectable import CompoundSelect

from smriti_backend.access.models import AccessLevel, BreakGlassGrant, ConversationAccess
from smriti_backend.auth.models import Role, User
from smriti_backend.conversations.models import Conversation

S = TypeVar("S", bound=Select[Any])


def active_break_glass(user: User) -> Select[Any]:
    """SQL selecting the conversation ids of `user`'s active break-glass grants."""
    return select(BreakGlassGrant.conversation_id).where(
        BreakGlassGrant.admin_id == user.id,
        BreakGlassGrant.revoked_at.is_(None),
        BreakGlassGrant.expires_at > func.now(),
    )


def direct_conversation_ids(
    user: User, level: AccessLevel = AccessLevel.VIEWER
) -> Select[Any] | CompoundSelect:
    """Owned or shared with `user` at `level` or above (no break-glass)."""
    owned = select(Conversation.id).where(Conversation.owner_id == user.id)
    if level == AccessLevel.OWNER:
        return owned
    shared = select(ConversationAccess.conversation_id).where(
        ConversationAccess.user_id == user.id,
        ConversationAccess.level.in_(level.at_least()),
    )
    return union(owned, shared)


def accessible_conversation_ids(user: User, level: AccessLevel = AccessLevel.VIEWER) -> Select[Any]:
    """SQL selecting the ids of conversations `user` can access at `level` or above,
    in `user`'s organization only."""
    ids: Select[Any] | CompoundSelect = direct_conversation_ids(user, level)
    if user.role == Role.ADMIN and level == AccessLevel.VIEWER:
        # Break-glass is read-only, and only while the user is still an admin.
        ids = union(ids, active_break_glass(user))
    return select(Conversation.id).where(
        Conversation.organization_id == user.organization_id,
        Conversation.id.in_(ids),
    )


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
    if conversation.organization_id != user.organization_id:
        return None
    if conversation.owner_id == user.id:
        return AccessLevel.OWNER
    grant = db.scalar(
        select(ConversationAccess.level).where(
            ConversationAccess.conversation_id == conversation.id,
            ConversationAccess.user_id == user.id,
        )
    )
    if grant is None and user.role == Role.ADMIN:
        stmt = active_break_glass(user).where(BreakGlassGrant.conversation_id == conversation.id)
        if db.scalar(stmt) is not None:
            return AccessLevel.VIEWER
    return grant

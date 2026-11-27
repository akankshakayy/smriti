"""Summarization prompts built by the context engine (CONTEXT_ENGINE_FOR_SUMMARIES).

Off by default: summaries keep using summary.extract@2 exactly, until the
summary golden set shows the engine does not make them worse. When on, each
part's prompt is summary.extract@3: the part's lines verbatim (same S1, S2, ...
refs, never condensed) plus the glossary terms, people and workspace notes they
make relevant, for the meeting's owner (whose permissions apply). Parts are cut
by tokens so they fit the session budget.
"""

import uuid
from collections.abc import Sequence

from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.auth.models import User
from smriti_backend.context.assembler import Assembler, Budgets, SessionInput, VerbatimLine
from smriti_backend.context.tokens import TokenCounter, get_token_counter
from smriti_backend.conversations.models import Conversation
from smriti_backend.llm import ContextItem, RenderedPrompt, get_prompt
from smriti_backend.settings import Settings
from smriti_worker.summarize import MAX_POINTS, MERGE_PROMPT, Line

EXTRACT_PROMPT = ("summary.extract", 5)  # v3 + the security rule (plan 6.3)
# Room for the <meeting_transcript> tags around a part's lines.
TAG_TOKENS = 16


class SummaryInputMissing(Exception):
    pass


class ContextPromptBuilder:
    prompt_version = ";".join(f"{n}@{v}" for n, v in (EXTRACT_PROMPT, MERGE_PROMPT))

    def __init__(
        self,
        sessions: sessionmaker[Session],
        conversation_id: uuid.UUID,
        language: str,
        assembler: Assembler,
        counter: TokenCounter,
        session_tokens: int,
    ) -> None:
        self._sessions = sessions
        self._conversation_id = conversation_id
        self._language = language
        self._assembler = assembler
        self._counter = counter
        self._session_tokens = session_tokens

    @classmethod
    def from_settings(
        cls,
        sessions: sessionmaker[Session],
        conversation_id: uuid.UUID,
        settings: Settings,
        language: str | None = None,
    ) -> "ContextPromptBuilder":
        counter = get_token_counter()
        return cls(
            sessions,
            conversation_id,
            language or settings.summary_language,
            Assembler(counter, Budgets.from_settings(settings)),
            counter,
            settings.context_session_tokens,
        )

    def chunks(self, lines: Sequence[Line]) -> list[list[Line]]:
        """Consecutive lines in parts that fit the session budget."""
        budget = self._session_tokens - TAG_TOKENS
        parts: list[list[Line]] = []
        size = 0
        for line in lines:
            cost = self._counter.count(line.render()) + 1
            if parts and size + cost <= budget:
                parts[-1].append(line)
                size += cost
            else:
                parts.append([line])
                size = cost
        return parts

    def build(self, chunk: Sequence[Line]) -> tuple[RenderedPrompt, list[ContextItem]]:
        with self._sessions() as db:
            conversation = db.get(Conversation, self._conversation_id)
            owner = db.get(User, conversation.owner_id) if conversation else None
            if owner is None:
                raise SummaryInputMissing(f"conversation {self._conversation_id} has no owner")
            context = self._assembler.assemble(
                db,
                owner,
                SessionInput(
                    conversation_id=self._conversation_id,
                    verbatim=[
                        VerbatimLine(line.ref, str(line.segment_id), line.render(), line.text)
                        for line in chunk
                    ],
                ),
            )
        prompt = get_prompt(*EXTRACT_PROMPT).render(
            max_points=str(MAX_POINTS), language=self._language, context=context.text
        )
        return prompt, context.context_items()

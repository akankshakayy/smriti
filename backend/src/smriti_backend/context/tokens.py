"""Token counting for context budgets.

With the configured model's tokenizer (`LLM_TOKENIZER_PATH`, a Hugging Face
tokenizer.json; `make llm-tokenizer` fetches Qwen2.5's) counts are exact. Without
it, an estimate that errs high so budgets still hold: 1 token per 2.5 ASCII
characters and 1.5 per other character. Measured on our transcripts with Qwen's
tokenizer: at most 0.35 tokens per ASCII character, and up to 1.37 per
Devanagari character (a word often costs more tokens than letters).

A chat request also pays for the template around each message
(`<|im_start|>role\\n ... <|im_end|>\\n` for Qwen): MESSAGE_OVERHEAD per message
plus REPLY_OVERHEAD. Checked against Ollama's own counts: they match exactly.

`token_gap` compares both counters with the real prompt token counts the
gateway stored in llm_snapshots.
"""

import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from smriti_backend.llm.models import LLMSnapshot
from smriti_backend.settings import get_settings

MESSAGE_OVERHEAD = 5
REPLY_OVERHEAD = 3


class TokenCounter(Protocol):
    name: str

    def count(self, text: str) -> int: ...


class EstimatingCounter:
    """Conservative: more tokens than the real tokenizer counts, not fewer."""

    name = "estimate"

    def count(self, text: str) -> int:
        ascii_chars = sum(1 for ch in text if ord(ch) < 128)
        return math.ceil(ascii_chars / 2.5 + 1.5 * (len(text) - ascii_chars))


class TokenizerCounter:
    def __init__(self, path: Path) -> None:
        from tokenizers import Tokenizer

        self._tokenizer = Tokenizer.from_file(str(path))
        self.name = f"tokenizer:{path.parent.name}"

    def count(self, text: str) -> int:
        return len(self._tokenizer.encode(text, add_special_tokens=False).ids)


def messages_tokens(counter: TokenCounter, messages: list[dict[str, str]]) -> int:
    """Prompt tokens of a chat request with these messages."""
    content = sum(counter.count(m["content"]) for m in messages)
    return content + MESSAGE_OVERHEAD * len(messages) + REPLY_OVERHEAD


@lru_cache
def get_token_counter() -> TokenCounter:
    path = get_settings().llm_tokenizer_path
    if path is not None and path.exists():
        return TokenizerCounter(path)
    return EstimatingCounter()


@dataclass(frozen=True)
class Gap:
    snapshot_id: str
    real: int
    counted: int

    @property
    def error(self) -> float:
        """Relative error: positive means the counter says more than the model."""
        return (self.counted - self.real) / self.real


def token_gap(db: Session, counter: TokenCounter, limit: int = 500) -> list[Gap]:
    """The counter against the real prompt token counts stored with snapshots."""
    snapshots = db.scalars(
        select(LLMSnapshot)
        .where(LLMSnapshot.prompt_tokens.is_not(None))
        .order_by(LLMSnapshot.created_at.desc())
        .limit(limit)
    )
    return [
        Gap(str(s.id), s.prompt_tokens, messages_tokens(counter, s.messages))
        for s in snapshots
        if s.prompt_tokens
    ]

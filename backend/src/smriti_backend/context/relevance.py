"""Which glossary terms and people a text mentions, across scripts.

A name or alias matches when its words appear in the text in order, compared
two ways: after `textnorm.basic` (same script, without case and punctuation)
and after `textnorm.romanized` (Devanagari and Roman spellings of a word share a
key, so "डीएमटी" written as an alias also catches a Roman transcript of it when
spelled out the same way, and "Priya" catches "प्रिया").
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from smriti_backend import textnorm


@dataclass(frozen=True)
class NormalizedText:
    basic: list[str]
    keys: list[str]


def normalize(text: str) -> NormalizedText:
    return NormalizedText(textnorm.basic(text).split(), textnorm.romanized(text).split())


def _count(haystack: Sequence[str], needle: Sequence[str]) -> list[int]:
    """Start positions of `needle` in `haystack` (whole words)."""
    n = len(needle)
    if n == 0 or n > len(haystack):
        return []
    first = needle[0]
    return [
        i
        for i in range(len(haystack) - n + 1)
        if haystack[i] == first and list(haystack[i : i + n]) == list(needle)
    ]


@dataclass(frozen=True)
class Mention:
    count: int
    # Where it is first mentioned (word index), for ranking ties.
    first: int


def mentions(text: NormalizedText, names: Iterable[str]) -> Mention | None:
    """How often any of `names` appears in `text`, or None if never."""
    positions: set[int] = set()
    for name in names:
        form = normalize(name)
        positions.update(_count(text.basic, form.basic))
        # Romanized keys of very short words collide too easily ("rm" / "राम"):
        # only names of 3+ characters are matched across scripts.
        if len("".join(form.keys)) >= 3:
            positions.update(_count(text.keys, form.keys))
    if not positions:
        return None
    return Mention(len(positions), min(positions))

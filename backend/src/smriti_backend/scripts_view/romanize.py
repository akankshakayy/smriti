"""Devanagari to Roman letters for the transcript's default view (plan 10.29).

Per Devanagari word, in this order:
1. a glossary term or person (the organization's spelling), matched across scripts;
2. the hand-checked dictionary of English words in Devanagari (`transliteration`);
3. a common Hindi word (`hindi_common.txt`): never English, romanized;
4. the first IndicXlit candidate (on the R730, `smriti_worker.xlit`) that is a common
   English word (`english_words.txt`, SCOWL size 35): English spelling;
5. else IndicXlit's best romanization (standard romanized Hindi), and with no IndicXlit
   candidates the rule-based `textnorm.romanize_word`.
Everything else in the line (Roman words, digits, punctuation, PII markers) is kept.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from rapidfuzz.distance import Levenshtein

from smriti_backend.textnorm import basic, phonetic_key, romanize_word
from smriti_backend.transliteration import english_in_devanagari

DATA = Path(__file__).with_name("data")
WORD = re.compile("[ऀ-ॣ०-ॿ]+")  # a run of Devanagari letters and marks
VERSION = "roman-1"


@lru_cache
def english_words() -> frozenset[str]:
    return frozenset((DATA / "english_words.txt").read_text(encoding="utf-8").split())


@lru_cache
def hindi_common() -> frozenset[str]:
    lines = (DATA / "hindi_common.txt").read_text(encoding="utf-8").splitlines()
    return frozenset(basic(w) for line in lines if not line.startswith("#") for w in line.split())


@lru_cache(maxsize=1)
def short_english() -> dict[str, str]:
    out = {}
    for line in (DATA / "short_english.txt").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#") and "=" in line:
            hi, en = line.split("=", 1)
            out[basic(hi.strip())] = en.strip()
    return out


LETTER = re.compile("[ऄ-हक़-ॡॲ-ॿ]")  # independent vowels and consonants


def letters(word: str) -> int:
    """Base letters of a Devanagari word (matras, halant and marks not counted)."""
    return len(LETTER.findall(word))


def devanagari_words(texts: Iterable[str]) -> list[str]:
    """The distinct Devanagari words of these lines (basic form), for IndicXlit."""
    return sorted({basic(w) for t in texts for w in WORD.findall(t) if basic(w)})


@dataclass
class Glossary:
    """Spellings to keep: canonical Roman spelling by phonetic key and by Devanagari."""

    by_key: dict[str, str] = field(default_factory=dict)
    by_devanagari: dict[str, str] = field(default_factory=dict)

    @classmethod
    def of(cls, entries: Iterable[tuple[str, Sequence[str]]]) -> "Glossary":
        """entries: (canonical spelling, aliases); single words only."""
        g = cls()
        for canonical, aliases in entries:
            if " " in canonical.strip() or not canonical.isascii():
                continue
            for name in (canonical, *aliases):
                b = basic(name)
                if not b or " " in b:
                    continue
                if b.isascii():
                    g.by_key.setdefault(phonetic_key(b), canonical)
                else:
                    g.by_devanagari.setdefault(b, canonical)
        return g

    def get(self, word: str) -> str | None:
        return self.by_devanagari.get(word) or self.by_key.get(phonetic_key(romanize_word(word)))


@dataclass
class Stats:
    words: int = 0
    glossary: int = 0
    dictionary: int = 0
    english: int = 0
    hindi: int = 0

    def add(self, kind: str) -> None:
        self.words += 1
        setattr(self, kind, getattr(self, kind) + 1)

    def as_dict(self) -> dict[str, int]:
        return dict(self.__dict__)


def _sound(word: str) -> str:
    return word.replace("ph", "f").replace("w", "v").replace("ee", "i").replace("oo", "u")


def choose(word: str, candidates: Sequence[str], glossary: Glossary) -> tuple[str, str]:
    """(Roman spelling, kind) for one Devanagari word (basic form)."""
    if (g := glossary.get(word)) is not None:
        return g, "glossary"
    if (e := english_in_devanagari().get(word)) is not None:
        return e, "dictionary"
    if (e := short_english().get(word)) is not None:
        return e, "dictionary"
    cands = [c.strip().lower() for c in candidates if c and c.strip().isascii()]
    # A sound-alike English candidate counts only for words of 3+ letters that are not
    # common Hindi words (short words: the hand-checked lists only).
    if letters(word) >= 3 and word not in hindi_common():
        english = [c for c in cands if c.isalpha() and c in english_words()]
        if english:
            # The English word closest in spelling to IndicXlit's best reading
            # (auther -> author, not other), the higher-ranked one on a tie.
            top = _sound(cands[0])
            return min(english, key=lambda c: Levenshtein.distance(_sound(c), top)), "english"
    return (cands[0] if cands else romanize_word(word)), "hindi"


def romanize_text(
    text: str,
    candidates: Mapping[str, Sequence[str]],
    glossary: Glossary,
    stats: Stats | None = None,
) -> str:
    """The line in Roman letters; `candidates`: IndicXlit's per word (basic form)."""

    def one(m: re.Match[str]) -> str:
        word = basic(m.group(0))
        if not word:
            return m.group(0)
        spelling, kind = choose(word, candidates.get(word, ()), glossary)
        if stats is not None:
            stats.add(kind)
        return spelling

    return WORD.sub(one, text).replace("॥", ".").replace("।", ".")

"""Glossary and script normalization of transcript text, without an LLM.

A derived version: the input is never changed; the caller gets new text plus a
list of every change (rule 2: raw ASR output stays as it was). Three steps, in
order, all deterministic:

1. **Junk**: U+FFFD, zero-width spaces and stray combining marks at the start of
   a word (e.g. a lone "ौ" some models put before every segment) are removed; a
   word that was only junk is dropped.
2. **Glossary**: a run of up to MAX_TERM_WORDS words that spells a glossary term
   or person (its own spelling or a listed alias, in either script) becomes the
   term as written in the glossary (AePS, not एईपीएस). Matched on `textnorm.basic`
   (exact) or, for longer keys, on the cross-script phonetic key.
3. **Script**: an English word written in Devanagari that the hand-checked
   dictionary lists (`transliteration`) is written in Roman script
   (मीटिंग -> meeting), so search finds it.

Never changed: a word containing a digit (amounts, dates, phone numbers), and any
word that is not junk, not a dictionary word and not part of a glossary match.
The only words ever written are glossary spellings and dictionary words, so a
name outside the glossary is never altered (CLAUDE.md rule 3).
"""

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from smriti_backend.textnorm import basic, phonetic_key, romanize_word

MAX_TERM_WORDS = 4
# A phonetic (cross-script) match needs a key at least this long; shorter ones
# collide with ordinary words, so they must match exactly.
MIN_PHONETIC_KEY = 5
ZERO_WIDTH = {"​", "﻿", "�"}
# Devanagari signs that cannot start a word: candrabindu, anusvara, visarga,
# nukta, dependent vowel signs, virama, stress signs, vowel signs ृ ॄ.
_LEADING_MARKS = re.compile("^[ऀ-ःऺ-ॏ॑-ॗॢॣ]+")
_DEVANAGARI = re.compile("[ऀ-ॿ]")
_EDGE = re.compile(r"^(\W*?)([\wऀ-ॣ०-ॿ‌‍]+)(\W*)$")


@dataclass(frozen=True)
class GlossaryEntry:
    """A glossary term or person: how it is written, and other spellings."""

    canonical: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Change:
    rule: str  # "junk" | "glossary" | "script"
    before: str
    after: str


def _has_digit(word: str) -> bool:
    return any(unicodedata.category(ch) == "Nd" for ch in word)


def _phonetic(word: str) -> str:
    return phonetic_key(romanize_word(word))


class Normalizer:
    def __init__(self, glossary: Iterable[GlossaryEntry], dictionary: Mapping[str, str]) -> None:
        self._dictionary = dictionary
        # word-key tuple -> canonical; exact (basic) and phonetic.
        self._exact: dict[tuple[str, ...], str] = {}
        self._phonetic: dict[tuple[str, ...], str] = {}
        for entry in glossary:
            for spelling in (entry.canonical, *entry.aliases):
                tokens = basic(spelling).split()
                if not tokens or len(tokens) > MAX_TERM_WORDS or any(map(_has_digit, tokens)):
                    continue
                self._exact.setdefault(tuple(tokens), entry.canonical)
                key = tuple(_phonetic(t) for t in tokens)
                if sum(map(len, key)) >= MIN_PHONETIC_KEY:
                    self._phonetic.setdefault(key, entry.canonical)

    def _junk(self, word: str) -> str:
        cleaned = "".join(ch for ch in word if ch not in ZERO_WIDTH)
        return _LEADING_MARKS.sub("", cleaned)

    def _glossary_match(self, cores: Sequence[str]) -> str | None:
        if any(_has_digit(c) for c in cores):
            return None
        keys = tuple(basic(c) for c in cores)
        if any(not k or " " in k for k in keys):
            return None
        if keys in self._exact:
            return self._exact[keys]
        return self._phonetic.get(tuple(_phonetic(k) for k in keys))

    def normalize(self, text: str) -> tuple[str, list[Change]]:
        changes: list[Change] = []
        words: list[str] = []
        for raw in text.split():
            cleaned = self._junk(raw)
            if cleaned != raw:
                changes.append(Change("junk", raw, cleaned))
            if cleaned.strip():
                words.append(cleaned)
        out: list[str] = []
        i = 0
        while i < len(words):
            matched = False
            for n in range(min(MAX_TERM_WORDS, len(words) - i), 0, -1):
                parts = [_EDGE.match(w) for w in words[i : i + n]]
                if not all(parts):
                    continue
                # Punctuation may only sit outside the run (a comma inside one would be lost).
                if any(p.group(3) for p in parts[:-1] if p) or any(
                    p.group(1) for p in parts[1:] if p
                ):
                    continue
                cores = [p.group(2) for p in parts if p]
                canonical = self._glossary_match(cores)
                if canonical is None:
                    continue
                lead, trail = parts[0].group(1), parts[-1].group(3)  # type: ignore[union-attr]
                new = f"{lead}{canonical}{trail}"
                before = " ".join(words[i : i + n])
                if new != before:
                    changes.append(Change("glossary", before, new))
                out.append(new)
                i += n
                matched = True
                break
            if matched:
                continue
            word = words[i]
            part = _EDGE.match(word)
            if part and not _has_digit(word) and _DEVANAGARI.search(part.group(2)):
                english = self._dictionary.get(basic(part.group(2)))
                if english:
                    new = f"{part.group(1)}{english}{part.group(3)}"
                    changes.append(Change("script", word, new))
                    word = new
            out.append(word)
            i += 1
        return " ".join(out), changes

    def normalize_word(self, word: str) -> str:
        """One timed word (no glossary runs across words): junk, single-word
        glossary terms, script."""
        text, _ = self.normalize(word)
        return text


def default_normalizer(glossary: Iterable[GlossaryEntry] = ()) -> Normalizer:
    from smriti_backend.transliteration import english_in_devanagari

    return Normalizer(glossary, english_in_devanagari())

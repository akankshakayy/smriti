"""Text normalization for scoring. The script and spelling folds live in the
backend (`smriti_backend.textnorm`) because the context engine matches glossary
terms and names with them too; what only scoring needs is here
(eval/golden/CONVENTIONS.md):

- number words in either script become digits (`numbers.fold_numbers`), on the
  reference and the hypothesis alike;
- "[unclear]" in a reference becomes one `UNCLEAR` marker word, which the WER
  alignment (`metrics.align`) lets absorb any hypothesis words at no cost; those
  words and the marker are left out of WER and CER and counted instead.
"""

import re

from smriti_backend.textnorm import basic, phonetic_key, romanize_word, romanized
from smriti_backend.transliteration import english_in_devanagari
from smriti_eval.numbers import fold_numbers

__all__ = ["UNCLEAR", "basic", "phonetic_key", "romanize_word", "romanized", "words"]

UNCLEAR = "<unclear>"  # never produced by `basic`, which keeps only word characters
UNCLEAR_PATTERN = re.compile(r"\[\s*unclear\s*\]", re.IGNORECASE)
# "2,500" and "2,50,000" are one number, not "2 500".
_DIGIT_GROUPS = re.compile(r"(?<=\d),(?=\d)")


def _level(token: str, level: str) -> str:
    if token.isascii() and token.isdigit():
        return token  # phonetic_key would fold "100" into "10"
    if level == "romanized":
        return phonetic_key(romanize_word(token))
    if level == "basic":
        return token
    if level == "script_equivalent":
        return english_in_devanagari().get(token, token)
    raise ValueError(f"unknown normalization level {level!r}")


def words(text: str, level: str = "romanized") -> list[str]:
    """Normalized words; each "[unclear]" span is one `UNCLEAR` word."""
    out: list[str] = []
    for i, piece in enumerate(UNCLEAR_PATTERN.split(text)):
        if i and (not out or out[-1] != UNCLEAR):
            out.append(UNCLEAR)
        tokens = fold_numbers(basic(_DIGIT_GROUPS.sub("", piece)).split())
        out += [_level(token, level) for token in tokens]
    return out


def scored(tokens: list[str]) -> list[str]:
    """The words that count towards the reference length."""
    return [t for t in tokens if t != UNCLEAR]

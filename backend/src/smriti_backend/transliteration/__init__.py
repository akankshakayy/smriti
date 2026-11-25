"""English words written in Devanagari (मीटिंग = meeting): a deterministic,
hand-checked dictionary (`en_devanagari.tsv`), used by the script-equivalent WER
(eval) and by transcript normalization (`transcript_normalize`).

Only unambiguous spellings are listed: a spelling that is also a Hindi word is
left out, so mapping it can never turn Hindi into English. Spellings are compared
after `textnorm.basic` (nukta dropped, chandrabindu as anusvara, case folded).
"""

from functools import lru_cache
from pathlib import Path

from smriti_backend.textnorm import basic

DICTIONARY = Path(__file__).with_name("en_devanagari.tsv")


class DictionaryError(ValueError):
    """The dictionary file is malformed or ambiguous."""


def parse(text: str) -> dict[str, str]:
    """Devanagari spelling (basic form) -> English word."""
    mapping: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip() or raw.startswith("#"):
            continue
        fields = raw.split("\t")
        if len(fields) != 2:
            raise DictionaryError(f"line {number}: expected english<TAB>spellings")
        english = basic(fields[0])
        if not english.isascii() or not english.isalpha():
            raise DictionaryError(f"line {number}: {fields[0]!r} is not one English word")
        for spelling in fields[1].split("|"):
            key = basic(spelling)
            if not key or " " in key or key.isascii():
                raise DictionaryError(f"line {number}: bad spelling {spelling!r}")
            if mapping.get(key, english) != english:
                raise DictionaryError(
                    f"line {number}: {spelling!r} is both {mapping[key]!r} and {english!r}"
                )
            mapping[key] = english
    return mapping


@lru_cache
def english_in_devanagari() -> dict[str, str]:
    return parse(DICTIONARY.read_text(encoding="utf-8"))


def to_latin(word: str) -> str | None:
    """The English word a Devanagari word (basic form) spells, if listed."""
    return english_in_devanagari().get(word)

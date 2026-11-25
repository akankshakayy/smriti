"""The glossary + script normalization (`smriti_backend.transcript_normalize`) as
a derived version of a recognizer's output, scored next to the output itself.

The glossary comes from Smriti's own tables (glossary terms and people, with
their aliases) when the database is reachable, plus `golden/glossary.tsv`
(term<TAB>alias|alias, # comments) for terms not entered in Smriti yet.
"""

import logging
from dataclasses import replace
from pathlib import Path

from smriti_backend.transcript_normalize import GlossaryEntry, Normalizer, default_normalizer
from smriti_worker.asr import AsrResult

logger = logging.getLogger(__name__)
GLOSSARY_FILE = Path(__file__).resolve().parents[2] / "golden" / "glossary.tsv"


def parse_glossary(text: str) -> list[GlossaryEntry]:
    entries = []
    for raw in text.splitlines():
        if not raw.strip() or raw.startswith("#"):
            continue
        term, _, aliases = raw.partition("\t")
        entries.append(
            GlossaryEntry(term.strip(), tuple(a.strip() for a in aliases.split("|") if a.strip()))
        )
    return entries


def glossary_from_db() -> list[GlossaryEntry]:
    """Glossary terms and people from Smriti's database; empty if unreachable."""
    try:
        from sqlalchemy import select

        from smriti_backend.context.models import GlossaryTerm, Person
        from smriti_backend.db import get_sessionmaker

        with get_sessionmaker()() as db:
            terms = [
                GlossaryEntry(t.term, tuple(t.aliases or ()))
                for t in db.scalars(select(GlossaryTerm))
            ]
            people = [
                GlossaryEntry(p.name, tuple(p.aliases or ())) for p in db.scalars(select(Person))
            ]
        return terms + people
    except Exception as exc:  # the eval also runs without a database
        logger.warning("glossary: database not used (%s)", type(exc).__name__)
        return []


def load_glossary(path: Path = GLOSSARY_FILE) -> list[GlossaryEntry]:
    entries = glossary_from_db()
    if path.exists():
        entries += parse_glossary(path.read_text(encoding="utf-8"))
    return entries


def derived(normalizer: Normalizer):  # noqa: ANN201 - returns asr_eval.Normalizer
    """AsrResult -> its normalized derived version (input unchanged)."""

    def apply(asr: AsrResult) -> AsrResult:
        segments = []
        for seg in asr.segments:
            text, _ = normalizer.normalize(seg.text)
            words = []
            for w in seg.words:
                new = normalizer.normalize_word(w.word.strip())
                if new:
                    words.append(replace(w, word=" " + new))
            segments.append(replace(seg, text=text, words=words))
        return replace(asr, segments=[s for s in segments if s.text])

    return apply


def build() -> tuple[Normalizer, int]:
    glossary = load_glossary()
    return default_normalizer(glossary), len(glossary)

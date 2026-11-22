"""Checking the LLM's replies for the Q&A agent: the search plan, the answer's
claims and their citations, and the verifier's verdicts.

Nothing the model writes is trusted as is. A planned search must be a valid
query (dates that are not dates are dropped); a claim must cite at least one ref
that rests on meeting segments (or document chunks), and refs to anything else
(the question, glossary, people, notes, unknown refs) are removed; a claim the
verifier does not explicitly support is not shown.
"""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from smriti_backend.guardrails.output import (
    AnswerReply,
    OutputSchemaError,
    PlanReply,
    VerdictReply,
    check_schema,
    scrub_text,
)

_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)
QUERY_MIN, QUERY_MAX = 2, 200
MAX_CLAIM_CHARS = 1000


class QAOutputError(Exception):
    """A reply that should be a JSON object is not (worth a retry: sampling, timeouts)."""


def parse_object(reply: str) -> dict[str, Any]:
    match = _FENCE.match(reply)
    try:
        data = json.loads(match.group(1) if match else reply)
    except json.JSONDecodeError as exc:
        raise QAOutputError(f"LLM reply is not JSON: {reply[:300]!r}") from exc
    if not isinstance(data, dict):
        raise QAOutputError(f"LLM reply is not a JSON object: {reply[:300]!r}")
    return data


# --- the plan -----------------------------------------------------------------------


@dataclass(frozen=True)
class PlannedSearch:
    query: str
    date_from: date | None = None
    date_to: date | None = None

    def arguments(self) -> dict[str, Any]:
        args: dict[str, Any] = {"query": self.query}
        if self.date_from:
            args["date_from"] = self.date_from.isoformat()
        if self.date_to:
            args["date_to"] = self.date_to.isoformat()
        return args


def _day(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _query(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())[:QUERY_MAX].strip()
    return text if len(text) >= QUERY_MIN else None


def plan_searches(
    reply: str | None, question: str, max_searches: int
) -> tuple[list[PlannedSearch], str | None]:
    """The searches to run: the question as asked first (so a bad plan never loses
    recall), then the planner's, deduplicated, at most `max_searches` in all.
    Returns them and why the plan was unusable, if it was."""
    searches: list[PlannedSearch] = []
    asked = _query(question)
    if asked:
        searches.append(PlannedSearch(asked))
    problem: str | None = None
    entries: object = None
    if reply is not None:
        try:
            data = parse_object(reply)
            check_schema(PlanReply, data)  # plan 6.4
            entries = data.get("searches")
        except (QAOutputError, OutputSchemaError) as exc:
            problem = str(exc)
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        query = _query(entry.get("query"))
        if query is None:
            continue
        start, end = _day(entry.get("date_from")), _day(entry.get("date_to"))
        if start and end and start > end:
            start, end = None, None  # nonsense range: search without it
        searches.append(PlannedSearch(query, start, end))
    unique: list[PlannedSearch] = []
    seen: set[tuple[str, date | None, date | None]] = set()
    for s in searches:
        key = (s.query.casefold(), s.date_from, s.date_to)
        if key not in seen:
            seen.add(key)
            unique.append(s)
    return unique[:max_searches], problem


# --- the answer ---------------------------------------------------------------------


@dataclass
class Claim:
    text: str
    refs: list[str]
    # What the refs rest on: transcript segment ids (or document chunk ids).
    cites: list[str]
    verdict: str | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "refs": self.refs,
            "segment_ids": self.cites,
            "verdict": self.verdict,
            "reason": self.reason,
        }


@dataclass
class ParsedAnswer:
    claims: list[Claim] = field(default_factory=list)
    dropped: list[dict[str, str]] = field(default_factory=list)


def _norm_ref(value: object) -> str:
    return str(value).strip().strip("[]").strip().upper()


def _ref_list(value: object) -> list[str]:
    if isinstance(value, str | int) and not isinstance(value, bool):
        value = [value]
    if not isinstance(value, list):
        return []
    # "R1, R2" in one string happens with small models.
    refs = [part for v in value for part in re.split(r"[,\s]+", _norm_ref(v)) if part]
    return list(dict.fromkeys(refs))


def parse_answer(reply: str, citable: Mapping[str, Sequence[str]], max_claims: int) -> ParsedAnswer:
    """Claims that cite at least one citable ref (mapped to what it rests on); the
    others are dropped with the reason."""
    data = parse_object(reply)
    try:
        check_schema(AnswerReply, data)  # plan 6.4
    except OutputSchemaError as exc:
        raise QAOutputError(f"{exc}: {reply[:300]!r}") from exc
    entries = data.get("answer") or []
    out = ParsedAnswer()
    for entry in entries:
        if isinstance(entry, str):
            entry = {"text": entry}
        if not isinstance(entry, dict):
            continue
        text = " ".join(str(entry.get("text") or "").split())[:MAX_CLAIM_CHARS]
        if not text:
            continue
        refs = [r for r in _ref_list(entry.get("citations")) if r in citable]
        if not refs:
            out.dropped.append({"text": text, "reason": "cites no meeting passage"})
            continue
        if len(out.claims) >= max_claims:
            out.dropped.append({"text": text, "reason": "over the claim limit"})
            continue
        cites = list(dict.fromkeys(c for r in refs for c in citable[r]))
        text, kinds = scrub_text(text)  # no PII in an answer (plan 6.4)
        if kinds:
            out.dropped.append({"text": text, "reason": f"PII redacted: {', '.join(kinds)}"})
        out.claims.append(Claim(text, refs, cites))
    return out


# --- the verdicts -------------------------------------------------------------------


def parse_verdicts(reply: str, claim_ids: Sequence[str]) -> dict[str, tuple[bool, str]]:
    """{claim id: (supported, reason)} for the claims the verifier judged. Only an
    explicit JSON true counts as supported."""
    data = parse_object(reply)
    try:
        check_schema(VerdictReply, data)  # plan 6.4
    except OutputSchemaError as exc:
        raise QAOutputError(f"{exc}: {reply[:300]!r}") from exc
    entries = data["verdicts"]
    known = set(claim_ids)
    out: dict[str, tuple[bool, str]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        cid = _norm_ref(entry.get("claim", ""))
        if cid not in known or cid in out:
            continue
        reason = " ".join(str(entry.get("reason") or "").split())[:500]
        out[cid] = (entry.get("supported") is True, reason)
    return out

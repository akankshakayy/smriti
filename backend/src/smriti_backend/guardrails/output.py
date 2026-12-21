"""Output validators (plan task 6.4): every AI output is checked before it is
stored, shown or sent.

1. **Schema:** each LLM reply must have the shape its prompt asks for
   (`SummaryReply`, `PointsReply`, `PlanReply`, `AnswerReply`, `VerdictReply`).
   The models accept the harmless variants small models produce (a citation
   as "S3", 3 or "S3, S4"), and refuse a wrong shape (`OutputSchemaError`).
2. **Citations:** every claim must cite ids that exist in what the model was
   shown. The parsers keep only known refs and drop claims left with none.
   Readers then show only citations the reader may open.
3. **No PII:** generated text is scrubbed with the PII detector
   (`scrub_text`) when stored, and again when read, which also covers rows made
   before the PII stage existed.
4. **Channels:** anything that leaves the app (notifications today, Teams and
   email later) goes through `for_channel`. It fails if a claim lacks a
   citation, and returns a copy with PII scrubbed from every string.

Pure functions, fast enough for every output.
"""

import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from smriti_backend.pii.detect import detect, redact

Citations = list[str | int] | str | int | None


class OutputSchemaError(Exception):
    """An LLM reply or an outgoing message does not have the required shape."""


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="allow")


class CitedText(_Lenient):
    text: str | None = None
    citations: Citations = None


class OwnedItem(CitedText):
    owner: str | None = None
    due: str | None = None


class SummaryReply(_Lenient):
    summary: list[CitedText | Any] = []
    decisions: list[CitedText | Any] = []
    commitments: list[OwnedItem | Any] = []
    action_items: list[OwnedItem | Any] = []


class PointsReply(_Lenient):
    points: list[CitedText | Any]


class TranslatedLine(_Lenient):
    ref: str | int | None = None
    text: str | None = None


class TranslationReply(_Lenient):
    lines: list[TranslatedLine | Any]


class PlannedSearch(_Lenient):
    query: Any = None
    date_from: Any = None
    date_to: Any = None


class PlanReply(_Lenient):
    searches: list[PlannedSearch | Any]


class AnswerReply(_Lenient):
    answer: list[CitedText | str | Any] | None = None


class GuideItem(_Lenient):
    text: str | None = None
    sections: list[str] | str | None = None


class AssistantReply(_Lenient):
    answer: list[GuideItem | Any] | None = None
    follow_up: str | None = None


class PlannedCall(_Lenient):
    tool: str | None = None
    arguments: dict[str, Any] | None = None


class ActReply(_Lenient):
    mode: str
    say: str | None = None
    calls: list[PlannedCall | Any] | None = None


class Verdict(_Lenient):
    claim: Any = None
    supported: Any = None
    reason: Any = None


class VerdictReply(_Lenient):
    verdicts: list[Verdict | Any]


def check_schema(schema: type[BaseModel], data: object) -> None:
    """Raise OutputSchemaError unless `data` has the shape `schema` describes."""
    try:
        schema.model_validate(data)
    except ValidationError as exc:
        fields = ", ".join(".".join(map(str, e["loc"])) or "reply" for e in exc.errors()[:5])
        raise OutputSchemaError(f"{schema.__name__}: wrong shape at {fields}") from exc


# --- PII ------------------------------------------------------------------------


def scrub_text(text: str) -> tuple[str, list[str]]:
    """`text` with any PII replaced by markers, and the kinds found."""
    spans = detect(text)
    if not spans:
        return text, []
    return redact(text, spans), [s.kind.value for s in spans]


def scrub_optional(text: str | None) -> str | None:
    return None if text is None else scrub_text(text)[0]


def _is_uuid(value: str) -> bool:
    if len(value) != 36:
        return False
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def scrub_payload(value: Any) -> tuple[Any, list[str]]:  # noqa: ANN401
    """A copy of a JSON-like value with PII scrubbed from every string. A string that
    is a whole UUID is an identifier, never PII: its digits can pass the Aadhaar or
    card checksums by chance (one random grant id did), so it is left as it is."""
    if isinstance(value, str):
        return (value, []) if _is_uuid(value) else scrub_text(value)
    if isinstance(value, list):
        found: list[str] = []
        out = []
        for v in value:
            clean, kinds = scrub_payload(v)
            out.append(clean)
            found += kinds
        return out, found
    if isinstance(value, dict):
        found, result = [], {}
        for k, v in value.items():
            clean, kinds = scrub_payload(v)
            result[k] = clean
            found += kinds
        return result, found
    return value, []


# --- channels -------------------------------------------------------------------


class ChannelClaim(BaseModel):
    text: str
    # At least one transcript segment or document chunk id.
    citations: list[str]


class ChannelMessage(BaseModel):
    """What may leave the app: a kind, an optional plain body, optional claims
    (each cited), and metadata. Validated, then scrubbed of PII."""

    model_config = ConfigDict(extra="allow")
    kind: str
    claims: list[ChannelClaim] = []


def for_channel(message: dict[str, Any]) -> dict[str, Any]:
    """The message as it may be sent: OutputSchemaError if it is malformed or a
    claim cites nothing; otherwise a copy with PII scrubbed from every string."""
    try:
        parsed = ChannelMessage.model_validate(message)
    except ValidationError as exc:
        raise OutputSchemaError(f"channel message: {exc.errors()[0]['msg']}") from exc
    if any(not c.citations for c in parsed.claims):
        raise OutputSchemaError("channel message: a claim without a citation cannot be sent")
    clean, _ = scrub_payload(message)
    return clean

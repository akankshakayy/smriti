"""The JSON Schema of each template's reply, for providers that enforce structured
output (`claude -p --json-schema`). They come from the same models the output
validators check (plan 6.4), which stay the real check: these schemas are as
lenient as those models, so the provider only guarantees the outer shape.

The models live with their callers; they are imported on first use so this
package does not import the domain modules at start-up.
"""

from functools import cache
from importlib import import_module
from typing import Any

# template name -> "module:ModelName"
_MODELS: dict[str, str] = {
    "summary.extract": "smriti_backend.guardrails.output:SummaryReply",
    "summary.merge": "smriti_backend.guardrails.output:SummaryReply",
    "summary.evaluate": "smriti_backend.summaries.evaluator:_Reply",
    "context.chunk_summary": "smriti_backend.guardrails.output:PointsReply",
    "context.section_summary": "smriti_backend.guardrails.output:PointsReply",
    "context.meeting_summary": "smriti_backend.guardrails.output:PointsReply",
    "qa.plan": "smriti_backend.guardrails.output:PlanReply",
    "qa.answer": "smriti_backend.guardrails.output:AnswerReply",
    "qa.verify": "smriti_backend.guardrails.output:VerdictReply",
    "actions.extract": "smriti_backend.actions.extraction:ActionsReply",
    "actions.verify": "smriti_backend.guardrails.output:VerdictReply",
    "actions.follow_up": "smriti_backend.actions.follow_up:FollowUpReply",
    "actions.follow_up_verify": "smriti_backend.guardrails.output:VerdictReply",
    "transcript.translate": "smriti_backend.guardrails.output:TranslationReply",
    "assistant.help": "smriti_backend.guardrails.output:AssistantReply",
    "assistant.act": "smriti_backend.guardrails.output:ActReply",
    "assistant.verify": "smriti_backend.guardrails.output:VerdictReply",
}

# Replies checked by their caller without a model of their own.
_PLAIN: dict[str, dict[str, Any]] = {
    "golden.questions": {
        "type": "object",
        "properties": {"questions": {"type": "array", "items": {"type": "object"}}},
        "required": ["questions"],
    },
}

ANY_OBJECT: dict[str, Any] = {"type": "object"}


@cache
def reply_schema(template_name: str) -> dict[str, Any]:
    """The reply schema for a template (any JSON object if it has none)."""
    if template_name in _PLAIN:
        return _PLAIN[template_name]
    ref = _MODELS.get(template_name)
    if ref is None:
        return ANY_OBJECT
    module, name = ref.split(":")
    schema: dict[str, Any] = getattr(import_module(module), name).model_json_schema()
    schema.pop("title", None)
    return schema


def known_templates() -> set[str]:
    return set(_MODELS) | set(_PLAIN)

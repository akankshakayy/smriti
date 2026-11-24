"""Every pinned template has the reply schema its validator checks, so a provider
that enforces structured output (claude -p --json-schema) gets the right shape."""

import json

from smriti_backend.guardrails.output import SummaryReply, check_schema
from smriti_backend.llm.prompts import all_prompts
from smriti_backend.llm.reply_schemas import known_templates, reply_schema


def test_every_template_has_a_reply_schema() -> None:
    names = {p.name for p in all_prompts()}
    assert names <= known_templates(), sorted(names - known_templates())
    for name in names:
        schema = reply_schema(name)
        assert schema.get("type") == "object", name
        json.dumps(schema)  # serializable, as sent on the command line


def test_schemas_are_as_lenient_as_the_validators() -> None:
    schema = reply_schema("summary.extract")
    assert schema["type"] == "object"
    check_schema(SummaryReply, {"summary": [{"text": "x", "citations": ["S1"]}], "extra": 1})
    assert reply_schema("no.such.template") == {"type": "object"}

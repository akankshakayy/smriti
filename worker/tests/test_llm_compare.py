"""Claude vs on-prem comparison (10.24): one judge grades held items; calls made for
the comparison are recorded as compare.* (never the meeting's own pipeline)."""

import json
import uuid

from smriti_backend.llm.gateway import LLMGateway
from smriti_backend.llm.testing import MemorySnapshotStore, ScriptedChatClient
from smriti_backend.summaries.models import SummaryItemKind
from smriti_worker.llm_compare import Prefixed, judge
from smriti_worker.summarize import Item, Line

LINES = [
    Line("S1", uuid.uuid4(), 0, "mic", "Speaker 1", "we ship the report on friday"),
    Line("S2", uuid.uuid4(), 4000, "mic", "Speaker 2", "i will check the numbers"),
]


def test_the_judge_counts_verdicts_and_missing_ones_are_unsupported() -> None:
    reply = {"verdicts": [{"item": "I1", "verdict": "supported", "reason": "said in S1"}]}
    store = MemorySnapshotStore()
    gateway = LLMGateway(ScriptedChatClient([json.dumps(reply)]), store)
    items = [
        Item(SummaryItemKind.DECISION, "Ship the report on Friday", ["S1"]),
        Item(SummaryItemKind.ACTION_ITEM, "Check the numbers", ["S2"], owner="Speaker 2"),
    ]
    counts = judge(items, LINES, gateway, uuid.uuid4())
    assert counts == {"supported": 1, "partial": 0, "unsupported": 1}
    (snap,) = store.snapshots
    assert snap.purpose == "summary.evaluate"
    assert "we ship the report on friday" in snap.messages[-1]["content"]


def test_comparison_calls_are_recorded_apart() -> None:
    store = MemorySnapshotStore()
    gateway = Prefixed(LLMGateway(ScriptedChatClient(["{}"]), store))
    from smriti_backend.llm import get_prompt

    prompt = get_prompt("summary.merge", 2).render(max_points="3", language="English", points="x")
    gateway.complete_json(prompt, purpose="summarize.extract", conversation_id=uuid.uuid4())
    assert store.snapshots[0].purpose == "compare.summarize.extract"

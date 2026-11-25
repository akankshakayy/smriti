"""Plans 16.2, 16.3, 16.7 without a database: the cost a provider reports reaches
the snapshot, cost arithmetic, date windows, and eval results reduced to numbers."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from smriti_backend.llm import get_prompt
from smriti_backend.llm.client import ChatResult, Message
from smriti_backend.llm.gateway import LLMGateway
from smriti_backend.llm.testing import MemorySnapshotStore, ScriptedChatClient
from smriti_backend.metrics.dashboard import _p95, window
from smriti_backend.metrics.evals import flatten_numbers, sanitize
from smriti_backend.metrics.meeting import Rates, cost_block, drop_reasons, step_of

PROMPT = get_prompt("summary.merge", 2).render(max_points="3", language="English", points="[P1] a")


class CostlyClient(ScriptedChatClient):
    def complete_json(self, messages: list[Message]) -> ChatResult:
        self.calls.append(messages)
        return ChatResult("{}", prompt_tokens=10, completion_tokens=2, cost_usd=0.0123)


def test_the_reported_cost_is_stored_on_the_snapshot() -> None:
    store = MemorySnapshotStore()
    LLMGateway(CostlyClient(), store).complete_json(PROMPT, purpose="summarize.merge")
    assert store.snapshots[0].cost_usd == 0.0123


def test_on_premises_calls_have_no_cost() -> None:
    store = MemorySnapshotStore()
    LLMGateway(ScriptedChatClient(["{}"]), store).complete_json(PROMPT, purpose="x")
    assert store.snapshots[0].cost_usd is None


def test_cost_block_in_rupees_keeps_the_claude_estimate_out_of_the_total() -> None:
    rates = Rates(sarvam_inr_per_audio_hour=30, onprem_inr_per_compute_hour=None, usd_to_inr=88)
    c = cost_block(3600, 0.25, 1800, rates)
    assert c["sarvam_inr"] == 30.0
    assert c["claude_usd"] == 0.25 and c["claude_inr_estimate"] == 22.0
    assert c["onprem_inr"] is None and c["onprem_compute_seconds"] == 1800
    assert c["total_inr"] == 30.0  # what is charged: Claude runs on a subscription
    assert c["rates_missing"] == ["ONPREM_INR_PER_COMPUTE_HOUR"]

    onprem = cost_block(0, None, 3600, Rates(None, 120.0, None))
    assert onprem["total_inr"] == 120.0 and onprem["rates_missing"] == []  # no Sarvam use

    no_fx = cost_block(0, 0.5, 0, Rates(30, None, None))
    assert no_fx["claude_inr_estimate"] is None and no_fx["rates_missing"] == ["USD_TO_INR"]


def test_steps_and_drop_reasons() -> None:
    assert step_of("summarize.extract") == "summary"
    assert step_of("summary.evaluate") == "evaluator"
    assert step_of("actions.follow_up_verify") == "follow_up"
    assert step_of("qa.plan") == "qa"
    assert step_of("something.new") == "other"
    dropped = [
        {"what": "assignee", "why": "not named", "title": "secret"},
        {"what": "assignee", "why": "not named"},
    ]
    assert drop_reasons(dropped) == {"assignee: not named": 2}


def test_window_defaults_to_the_last_30_local_days() -> None:
    tz = ZoneInfo("Asia/Kolkata")
    lo, hi, first, last = window(None, None, tz, date(2026, 11, 25))
    assert (first, last) == (date(2026, 10, 27), date(2026, 11, 25))
    assert lo == datetime(2026, 10, 26, 18, 30, tzinfo=UTC)  # midnight IST
    assert hi == datetime(2026, 11, 25, 18, 30, tzinfo=UTC)
    _, _, first, last = window(date(2026, 11, 20), date(2026, 11, 10), tz, date(2026, 11, 25))
    assert (first, last) == (date(2026, 11, 10), date(2026, 11, 20))  # swapped


def test_p95() -> None:
    assert _p95([]) is None
    assert _p95([5]) == 5
    assert _p95(list(range(1, 101))) == 95


def test_flatten_keeps_numbers_only() -> None:
    assert flatten_numbers(
        {"wer": 0.5, "note": "text", "ok": True, "breakdown": {"overlap": {"wer": 0.7}}, "l": [1]}
    ) == {"wer": 0.5, "breakdown.overlap.wer": 0.7}


def test_sanitize_drops_every_text_field() -> None:
    clean = sanitize(
        {
            "suite": "qa",
            "run_at": "2026-11-24T10:00:00+00:00",
            "config": {"model": "qwen", "prompts": "qa.plan@1", "embedding_model": "bge-m3"},
            "totals": {"recall_at_5": 0.8},
            "questions": [
                {
                    "id": "q-launch",
                    "question": "kab launch hoga?",
                    "reference_status": "verified",
                    "conversation_id": "not-a-uuid",
                    "recall_at_5": 1.0,
                    "hits": [{"text": "launch in march"}],
                }
            ],
        }
    )
    assert clean["samples"] == [
        {"id": "q-launch", "reference_status": "verified", "recall_at_5": 1.0}
    ]
    assert clean["verified_samples"] == 1 and clean["model"] == "qwen"
    assert "kab" not in str(clean) and "march" not in str(clean)


def test_sanitize_refuses_files_that_are_not_eval_results() -> None:
    with pytest.raises(ValueError):
        sanitize({"run_at": "2026-11-24T10:00:00+00:00"})
    with pytest.raises(ValueError):
        sanitize({"suite": "asr"})


def test_the_startup_backfill_never_stops_the_app(monkeypatch: pytest.MonkeyPatch) -> None:
    import smriti_backend.metrics.collect as collect
    from smriti_backend.ops import supervisor

    def boom(*args: object) -> int:
        raise RuntimeError("storage unreachable")

    monkeypatch.setattr(collect, "backfill_runs", boom)
    monkeypatch.setattr("smriti_backend.db.get_sessionmaker", lambda: None)
    monkeypatch.setattr("smriti_backend.storage.get_storage", lambda: None)
    supervisor.backfill_metrics()  # logged, not raised

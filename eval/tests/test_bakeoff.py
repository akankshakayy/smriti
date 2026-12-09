"""Bake-off (0.2.4): it may only ever touch its own scratch database and storage."""

import json
import os
import uuid
from pathlib import Path
from unittest import mock

import pytest

from smriti_eval import bakeoff_run
from smriti_eval.bakeoff import transcript_changes


def test_settings_name_the_scratch_database_role_and_storage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Its own Settings object (plan 3.11): os.environ and the cached settings are
    never changed, and the run connects as the scratch role."""
    from smriti_backend.settings import get_settings

    monkeypatch.setenv("POSTGRES_DB", "smriti")
    monkeypatch.setenv("SCRATCH_POSTGRES_PASSWORD", "synthetic")
    before = dict(os.environ)
    meeting = str(uuid.uuid4())
    settings = bakeoff_run.bakeoff_settings(meeting, "gpt-oss-20b", tmp_path / "scratch-g")
    assert dict(os.environ) == before
    assert settings.postgres_db == "smriti_bakeoff"
    assert settings.postgres_user == settings.scratch_postgres_user != get_settings().postgres_user
    assert "scratch-" in str(settings.storage_dir)
    # Only the separate checks may go to Claude; the open model writes the outputs.
    assert settings.llm_provider == "ollama" and settings.llm_claude_model_summarize == ""
    assert settings.llm_claude_model_summary_evaluate == "haiku"
    assert settings.cloud_allowed_recordings == {uuid.UUID(meeting)}
    assert not settings.cloud_llm_all_meetings and settings.cloud_allowed_from is None


def test_refuses_when_the_target_is_the_dev_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """Even a settings object that names the dev database never reaches DROP."""
    from smriti_backend.ops.db_guard import UnsafeDatabaseError
    from smriti_backend.settings import Settings

    monkeypatch.setenv("SCRATCH_POSTGRES_PASSWORD", "synthetic")
    with (
        mock.patch("smriti_backend.ops.db_guard.create_engine") as engine,
        pytest.raises(UnsafeDatabaseError),
    ):
        bakeoff_run.prepare(Settings(postgres_db="smriti"))  # type: ignore[call-arg]
    engine.assert_not_called()


def test_a_changed_transcript_stops_the_bakeoff() -> None:
    summary = {"transcript_id": "t1"}
    same = [{"transcript_id": "t1", "edited": False, "speaker_moved": False}]
    assert transcript_changes(summary, same) == []
    edited = [{"transcript_id": "t1", "edited": True, "speaker_moved": False}]
    assert "corrected" in transcript_changes(summary, edited)[0]
    moved = [{"transcript_id": "t1", "edited": False, "speaker_moved": True}]
    assert "moved" in transcript_changes(summary, moved)[0]
    other = [{"transcript_id": "t2"}]
    assert "not of the transcript version" in transcript_changes(summary, other)[0]


def test_report_numbers_and_blind_page(tmp_path: Path) -> None:
    """Synthetic meeting: numbers only in report.md, review page hides the mapping."""
    from smriti_eval import bakeoff_report

    seg = [
        {"id": f"s{i}", "start_ms": i * 1000, "end_ms": i * 1000 + 900,
         "speaker_label": "Speaker 1", "text": f"synthetic line {i}"}
        for i in range(3)
    ]  # fmt: skip
    (tmp_path / "segments.json").write_text(json.dumps(seg))
    (tmp_path / "summary.json").write_text(json.dumps({
        "model": "claude-sonnet", "pass_rate": 1.0, "hidden_count": 1,
        "items": [{"kind": "decision", "text": "Ship the blue widget", "owner": None,
                   "due": None, "citations": ["s1"], "verdict": "supported"}],
    }))  # fmt: skip
    (tmp_path / "action_points.json").write_text("[]")
    run = {
        "stages": [{"stage": "summarize", "ok": True, "retries": 1, "seconds": 12.0}],
        "calls": [
            {"purpose": "summarize.extract", "status": "succeeded", "prompt_tokens": 10,
             "completion_tokens": 5, "latency_ms": 1000, "valid_json": True},
            {"purpose": "summarize.extract", "status": "failed", "prompt_tokens": 10,
             "completion_tokens": 5, "latency_ms": 1000, "valid_json": False},
            {"purpose": "summary.evaluate", "status": "succeeded", "prompt_tokens": 3,
             "completion_tokens": 1, "latency_ms": 10, "valid_json": None},
        ],
        "summary": {"pass_rate": 0.5, "items": [
            {"kind": "decision", "text": "Ship the blue widget now", "owner": None,
             "due": None, "citations": ["s1"], "verdict": "supported"},
            {"kind": "point", "text": "Invented", "owner": None, "due": None,
             "citations": ["s9"], "verdict": "unsupported"},
        ]},
        "summary_dropped": [{"reason": "no_valid_citation"}],
        "actions": {"proposed_and_kept": [], "dropped": [{"reason": "unverified"}]},
    }  # fmt: skip
    (tmp_path / "gpt-oss-20b.json").write_text(json.dumps(run))
    report = bakeoff_report.build("m", tmp_path)
    m = report["models"]["gpt-oss-20b"]
    assert m["valid_json"] == {"valid": 1, "calls": 2, "rate": 0.5}
    assert m["citations"]["kept_valid"] == 1 and m["citations"]["kept"] == 2
    assert m["overlap_with_claude_shown_items"]["matched"] == 1
    assert m["shown_items"] == 1 and report["models"]["sarvam-30b"] == {"status": "not run"}
    md = (tmp_path / "report.md").read_text()
    assert "synthetic line" not in md and "blue widget" not in md
    page = (tmp_path / "review.html").read_text()
    key = json.loads((tmp_path / "review-key.json").read_text())
    assert sorted(key.values()) == ["claude", "gpt-oss-20b"]
    assert "Invented" not in page  # unsupported items are not shown, as in production
    bakeoff_report.build("m", tmp_path)
    assert json.loads((tmp_path / "review-key.json").read_text()) == key  # stable order


def test_session_sign_in_uses_the_refresh_endpoint() -> None:
    """--session: the browser's refresh token (pasted, quotes allowed) gives an access
    token through /auth/refresh; no password is sent."""
    import io

    from smriti_eval.golden_meetings import Api

    sent = []

    def fake_urlopen(request: object, timeout: float) -> object:
        sent.append((request.full_url, json.loads(request.data)))  # type: ignore[attr-defined]
        return io.BytesIO(b'{"access_token": "synthetic-access"}')

    api = Api("https://example.invalid/api")
    with mock.patch("urllib.request.urlopen", fake_urlopen):
        api.use_session(' "synthetic-refresh"\n')
    assert sent == [
        ("https://example.invalid/api/auth/refresh", {"refresh_token": "synthetic-refresh"})
    ]
    assert api.token == "synthetic-access"


def test_a_stopped_run_resumes_after_its_last_finished_stage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Progress is saved per stage: a crash in evaluate_summary, then a second run
    skips summarize and continues; --fresh starts over."""
    import smriti_backend.home.preferences as preferences
    import smriti_backend.llm.gateway as gateway_module
    import smriti_backend.summaries.evaluator as evaluator
    import smriti_worker.actions as actions
    import smriti_worker.summarize as summarize

    meeting = str(uuid.uuid4())
    (tmp_path / meeting).mkdir()
    monkeypatch.setenv("SCRATCH_POSTGRES_PASSWORD", "synthetic")
    monkeypatch.setattr(bakeoff_run, "BAKEOFF_DIR", tmp_path)
    scratch = bakeoff_run.Scratch(settings=None, sessions=mock.MagicMock(), storage=None)
    state = {"exists": False, "prepared": 0}

    def prepare(settings: object) -> object:
        state["prepared"] += 1
        state["exists"] = True
        return scratch

    monkeypatch.setattr(
        bakeoff_run, "connect_existing", lambda s: scratch if state["exists"] else None
    )
    monkeypatch.setattr(bakeoff_run, "_imported", lambda s, c: True)
    monkeypatch.setattr(bakeoff_run, "done_in_database", lambda s, c: {})
    monkeypatch.setattr(bakeoff_run, "prepare", prepare)
    monkeypatch.setattr(bakeoff_run, "import_meeting", lambda f, s: uuid.UUID(meeting))
    monkeypatch.setattr(bakeoff_run, "collect", lambda c, s: {})
    monkeypatch.setattr(bakeoff_run.time, "monotonic", iter(range(0, 10**6, 5)).__next__)
    monkeypatch.setattr(gateway_module, "build_gateway", lambda s, se: None)
    monkeypatch.setattr(preferences, "summary_language_for", lambda db, c, d: "en")
    calls: list[str] = []
    monkeypatch.setattr(summarize, "summarize_conversation", lambda *a: calls.append("sum"))
    monkeypatch.setattr(actions, "run_extraction", lambda *a: calls.append("act"))

    def evaluation_crashes(*a: object) -> None:
        calls.append("eval")
        raise KeyboardInterrupt  # the process stops (timeout, restart)

    monkeypatch.setattr(evaluator, "evaluate_summary", evaluation_crashes)
    with pytest.raises(KeyboardInterrupt):
        bakeoff_run.run(meeting, "sarvam-30b")
    progress = json.loads((tmp_path / meeting / "sarvam-30b.progress.json").read_text())
    assert progress["stages"]["summarize"]["ok"] and "evaluate_summary" not in progress["stages"]
    assert progress["database"] == "smriti_sarvam_bakeoff"

    monkeypatch.setattr(evaluator, "evaluate_summary", lambda *a: calls.append("eval"))
    bakeoff_run.run(meeting, "sarvam-30b")
    assert calls == ["sum", "eval", "eval", "act"] and state["prepared"] == 1
    result = json.loads((tmp_path / meeting / "sarvam-30b.json").read_text())
    assert [s["stage"] for s in result["stages"]] == list(bakeoff_run.STAGES)

    bakeoff_run.run(meeting, "sarvam-30b", fresh=True)
    assert state["prepared"] == 2 and calls[-3:] == ["sum", "eval", "act"]

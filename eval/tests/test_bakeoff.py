"""Bake-off (0.2.4): it may only ever touch its own scratch database and storage."""

import os
import uuid
from pathlib import Path
from unittest import mock

import pytest

from smriti_eval import bakeoff_run
from smriti_eval.bakeoff import transcript_changes


@pytest.fixture(autouse=True)
def fresh_settings() -> object:
    """Settings, engines and storage read here must not leak into other tests."""
    yield
    from smriti_backend.db import get_engine, get_sessionmaker
    from smriti_backend.llm.gateway import get_gateway
    from smriti_backend.settings import get_settings
    from smriti_backend.storage import get_storage

    for cached in (get_settings, get_engine, get_sessionmaker, get_storage, get_gateway):
        cached.cache_clear()


def test_refuses_any_database_but_the_scratch_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("POSTGRES_DB", "smriti")  # the developer's own database
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path / "scratch-x" / "storage"))
    with pytest.raises(RuntimeError, match="refusing to use database 'smriti'"):
        bakeoff_run.scratch_settings()
    with pytest.raises(RuntimeError, match="refusing"):
        bakeoff_run.recreate_database()  # never reaches DROP DATABASE


def test_configure_names_the_scratch_database_and_storage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("POSTGRES_DB", "smriti")
    meeting = str(uuid.uuid4())
    with mock.patch.dict(os.environ):  # configure() changes the environment: undo it
        env = bakeoff_run.configure(meeting, "gpt-oss-20b", tmp_path / "scratch-gpt-oss-20b")
        settings = bakeoff_run.scratch_settings()
    assert env["POSTGRES_DB"] == "smriti_bakeoff"
    assert settings.postgres_db == "smriti_bakeoff"
    assert "scratch-" in str(settings.storage_dir)
    # Only the separate checks may go to Claude; the open model writes the outputs.
    assert env["LLM_CLAUDE_MODEL_SUMMARIZE"] == env["LLM_CLAUDE_MODEL_ACTIONS_EXTRACT"] == ""
    assert env["CLOUD_ALLOWED_RECORDINGS"] == meeting and env["CLOUD_LLM_ALL_MEETINGS"] == "false"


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

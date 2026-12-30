"""10.79: transcription code goes live only after real recordings passed end to end."""

import json
import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest

import eko_deploy
from smriti_worker import release_check
from smriti_worker.release_check import WATCHED, fingerprint, problems

ROOT = Path(__file__).resolve().parents[2]


def copy(tmp_path: Path) -> Path:
    for name in (*WATCHED, "eko-deploy.toml"):
        source = ROOT / name
        files = source.rglob("*.py") if source.is_dir() else [source]
        for f in files:
            target = tmp_path / f.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(f.read_bytes())
    return tmp_path


def test_the_fingerprint_follows_code_and_settings_of_transcription(tmp_path: Path) -> None:
    root = copy(tmp_path)
    before = fingerprint(root)
    assert before == fingerprint(ROOT)
    config = root / "eko-deploy.toml"
    text = config.read_text()
    config.write_text(text.replace('LOG_LEVEL = "INFO"', 'LOG_LEVEL = "DEBUG"'))
    assert fingerprint(root) == before  # has nothing to do with transcription
    config.write_text(text.replace('DIARIZATION_METHOD = "windowed"', 'DIARIZATION_METHOD = "x"'))
    assert fingerprint(root) != before
    config.write_text(text)
    with (root / "worker/src/smriti_worker/windowed.py").open("a") as f:
        f.write("# changed")
    assert fingerprint(root) != before


@pytest.mark.parametrize("answer", ["", "not json", json.dumps({"fingerprint": "old"})])
def test_the_gate_is_closed_until_exactly_this_code_passed(
    monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    said = {"text": answer}
    monkeypatch.setattr(
        eko_deploy,
        "ssh",
        lambda command, **_: subprocess.CompletedProcess(command, 0, said["text"].encode(), b""),
    )
    assert not eko_deploy.release_check_gate()[0]
    said["text"] = json.dumps({"fingerprint": fingerprint(eko_deploy.ROOT)})
    assert eko_deploy.release_check_gate()[0]


def result(**changes: Any) -> dict[str, Any]:  # noqa: ANN401
    track = {
        "track_id": str(uuid.uuid4()),
        "source": "mic",
        "duration_ms": 60_000,
        "recognition_ms": 1,
        "segments": [{"start_ms": 0, "end_ms": 5000, "text": "namaste", "speaker": 0}],
        "turns": [{"start_ms": 0, "end_ms": 40_000, "speaker": 0}],
        "speakers": [{"speaker": 0, "seconds": 40.0, "embedding": [0.1] * 8}],
        "handled_windows": [{"start_ms": 0, "end_ms": 9000, "how": "simple"}],
        **changes,
    }
    return {
        "model": "m",
        "diarization_model": "d",
        "embedding_model": "e",
        "tracks": [track],
        "metrics": {},
    }


def test_a_result_is_checked_as_the_app_would() -> None:
    assert problems(result(), 45) == []
    assert problems(result(segments=[]), 45) == ["no text"]
    assert problems(result(), 100) == ["speakers cover only 40 s of 100 s of speech"]
    assert problems(result(duration_ms=2000), 45) == ["a line lies outside the recording"]


def test_one_recording_is_not_enough(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Engines:
        def __init__(self, _settings: object) -> None: ...
        def load(self) -> None: ...

    monkeypatch.setattr("smriti_worker.indic_worker.Engines", Engines)
    monkeypatch.setattr(release_check, "check_recording", lambda *_: {"problems": []})
    monkeypatch.setattr(release_check, "check_window", lambda *_: {"problems": []})
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "audio.webm").write_bytes(b"x")
        assert release_check.run(tmp_path, None, ROOT, tmp_path / "passed.json") is (name == "b")  # type: ignore[arg-type]
        assert (tmp_path / "passed.json").exists() is (name == "b")

    def broken(*_: object) -> dict[str, Any]:
        raise RuntimeError("stopped")

    monkeypatch.setattr(release_check, "check_recording", broken)
    assert not release_check.run(tmp_path, None, ROOT, tmp_path / "passed.json")  # type: ignore[arg-type]
    assert not (tmp_path / "passed.json").exists()  # an older pass no longer counts

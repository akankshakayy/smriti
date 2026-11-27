"""Comparison page: every golden call's drafts side by side, local only, read only,
labelled coverage, not accuracy. Synthetic data only."""

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from smriti_eval import compare


def _draft(name: str, lines: list[tuple[int, str, str]], on_prem: bool = True) -> dict:
    return {
        "name": name,
        "provider": "p",
        "model": f"model of {name}",
        "on_prem": on_prem,
        "produced": "2026-11-27",
        "notes": "",
        "lines": [
            {"track": "call", "start_ms": s, "end_ms": s + 900, "speaker": sp, "text": t}
            for s, sp, t in lines
        ],
    }


@pytest.fixture
def root(tmp_path: Path) -> Path:
    call = tmp_path / "sahayak-call-1"
    (call / "audio").mkdir(parents=True)
    (call / "audio" / "call.mp3").write_bytes(bytes(range(256)) * 4)
    (call / "drafts").mkdir()
    listed = _draft("sarvam", [(1000, "B (CSP)", "haan ji"), (0, "A (RM)", "hello sir")], False)
    (call / "drafts" / "sarvam.json").write_text(json.dumps(listed))
    # A new draft a run wrote before updating meta.json: still shown.
    new = _draft("indic_transcribe_core_native_pieces_int8", [(0, "Speaker 1", "hello sir ji")])
    (call / "drafts" / "indic_transcribe_core_native_pieces_int8.json").write_text(json.dumps(new))
    (call / "drafts" / "half-written.json").write_text("{")
    meta = {
        "id": "sahayak-call-1",
        "title": "Sahayak call #1",
        "source": "sahayak_call",
        "language": "hinglish",
        "reference_status": "to_correct",
        "origin": {"duration_s": 12.0},
        "tracks": [{"source": "call", "audio": "audio/call.mp3", "sha256": "0" * 64}],
        "drafts": [{"name": "sarvam", "file": "drafts/sarvam.json"}],
    }
    (call / "meta.json").write_text(json.dumps(meta))
    meeting = tmp_path / "meeting-clip"
    meeting.mkdir()
    (meeting / "meta.json").write_text(
        json.dumps({"id": "meeting-clip", "source": "smriti_meeting", "tracks": []})
    )
    return tmp_path


def test_lists_only_sahayak_calls_with_words_per_system(root: Path) -> None:
    data = compare.list_calls(root)
    assert data["label"] == "coverage, not accuracy"
    assert [c["id"] for c in data["calls"]] == ["sahayak-call-1"]
    assert data["systems"] == ["sarvam", "indic_transcribe_core_native_pieces_int8"]
    assert data["calls"][0]["words"] == {
        "sarvam": 4,
        "indic_transcribe_core_native_pieces_int8": 3,
    }


def test_call_detail_has_audio_lines_in_time_order_and_speakers(root: Path) -> None:
    detail = compare.call_detail(root, "sahayak-call-1")
    assert detail["tracks"] == [{"source": "call", "audio": "audio/call.mp3"}]
    sarvam = detail["drafts"][0]
    assert sarvam["name"] == "sarvam" and sarvam["on_prem"] is False
    assert [line["text"] for line in sarvam["lines"]] == ["hello sir", "haan ji"]
    assert sarvam["speakers"] == ["A (RM)", "B (CSP)"]
    with pytest.raises(FileNotFoundError):
        compare.call_detail(root, "meeting-clip")  # not a Sahayak call
    with pytest.raises(FileNotFoundError):
        compare.call_detail(root, "../etc")


@pytest.fixture
def server(root: Path) -> Iterator[str]:
    handler = type("H", (compare.CompareHandler,), {"root": root})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _get(url: str, headers: dict[str, str] | None = None, method: str = "GET") -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(request) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""


def test_server_serves_page_data_and_audio_locally_and_read_only(server: str) -> None:
    status, page = _get(f"{server}/")
    assert status == 200 and b"Coverage, not accuracy" in page
    assert b"http://" not in page and b"https://" not in page  # nothing loads from elsewhere
    assert _get(f"{server}/call/sahayak-call-1")[0] == 200
    status, body = _get(f"{server}/api/calls/sahayak-call-1")
    assert status == 200 and len(json.loads(body)["drafts"]) == 2
    assert _get(f"{server}/audio/sahayak-call-1/audio/call.mp3")[0] == 200
    assert _get(f"{server}/audio/sahayak-call-1/meta.json")[0] == 404
    assert _get(f"{server}/api/calls", {"Host": "attacker.example"})[0] == 403
    assert _get(f"{server}/api/calls", method="POST")[0] == 405


def test_the_page_is_never_deployed_and_the_data_never_committed() -> None:
    repo = Path(__file__).resolve().parents[2]
    dockerfile = (repo / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    # Only eval/pyproject.toml is copied (the workspace lock needs it), never the code.
    copies = [
        line for line in dockerfile.splitlines() if line.startswith("COPY") and "eval" in line
    ]
    assert copies == ["COPY eval/pyproject.toml eval/pyproject.toml"]
    ignore = (repo / ".gitignore").read_text(encoding="utf-8")
    assert "eval/golden/**" in ignore

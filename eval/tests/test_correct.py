"""Correction page: the reference is typed by a person, and every save says who and when."""

import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from smriti_eval import correct
from smriti_eval.golden import load_sample, scorable

NOW = datetime(2026, 11, 25, 10, 0, tzinfo=UTC)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    sample = tmp_path / "s1"
    (sample / "audio").mkdir(parents=True)
    (sample / "audio" / "call.mp3").write_bytes(bytes(range(256)) * 4)
    (sample / "drafts").mkdir()
    (sample / "drafts" / "d.json").write_text(
        json.dumps({"name": "d", "lines": [{"track": "call", "start_ms": 0, "end_ms": 900,
                                            "speaker": "A", "text": "draft words"}]})
    )  # fmt: skip
    meta = {
        "id": "s1",
        "reference_status": "to_correct",
        "meeting_type": "phone",
        "tracks": [{"source": "call", "audio": "audio/call.mp3", "sha256": "0" * 64}],
        "drafts": [{"name": "d", "file": "drafts/d.json"}],
        "corrections": [],
    }
    (sample / "meta.json").write_text(json.dumps(meta))
    return tmp_path


LINES = [
    {"track": "call", "start_ms": 1200, "end_ms": 2500, "speaker": "CSP", "text": "हाँ  जी"},
    {"track": "call", "start_ms": 0, "end_ms": 1100, "speaker": "RM", "text": "hello sir"},
]


def test_page_starts_empty_with_drafts_beside_it(root: Path) -> None:
    detail = correct.sample_detail(root, "s1")
    assert detail["reference"] == []
    assert detail["drafts"][0]["lines"][0]["text"] == "draft words"


def test_save_needs_a_name(root: Path) -> None:
    with pytest.raises(correct.CorrectionError, match="name"):
        correct.save_reference(root, "s1", {"by": " ", "lines": LINES}, "u@host", NOW)


def test_save_writes_a_reference_the_scorer_reads_and_logs_who(root: Path) -> None:
    meta = correct.save_reference(
        root, "s1", {"by": "Akanksha", "lines": LINES, "tags": ["overlap", "bogus"]}, "u@h", NOW
    )
    assert meta["reference_status"] == "to_correct"  # saved, not verified
    assert meta["tags"] == ["overlap"]
    assert meta["corrections"] == [
        {"by": "Akanksha", "machine_user": "u@h", "at": "2026-11-25T10:00:00+00:00",
         "action": "saved", "lines": 2, "words": 4},
    ]  # fmt: skip
    sample = load_sample(root / "s1")
    assert [(ln.start_ms, ln.text) for ln in sample.lines] == [(0, "hello sir"), (1200, "हाँ जी")]
    assert [t.speaker for t in sample.turns] == ["RM", "CSP"]
    assert scorable([sample]) == []
    # Reopening the page shows what was saved, speakers included.
    reference = correct.sample_detail(root, "s1")["reference"]
    assert [r["speaker"] for r in reference] == ["RM", "CSP"]


def test_verify_needs_text_and_speaker_and_records_the_verifier(root: Path) -> None:
    incomplete = [{**LINES[0], "speaker": ""}]
    with pytest.raises(correct.CorrectionError, match="speaker"):
        correct.save_reference(
            root, "s1", {"by": "A", "lines": incomplete, "verify": True}, "u", NOW
        )
    with pytest.raises(correct.CorrectionError, match="empty"):
        correct.save_reference(root, "s1", {"by": "A", "lines": [], "verify": True}, "u", NOW)
    meta = correct.save_reference(root, "s1", {"by": "A", "lines": LINES, "verify": True}, "u", NOW)
    assert (meta["reference_status"], meta["verified_by"]) == ("verified", "A")
    assert len(scorable([load_sample(root / "s1")])) == 1
    # Editing a verified sample without verifying again takes it out of scoring.
    meta = correct.save_reference(root, "s1", {"by": "B", "lines": LINES}, "u", NOW)
    assert meta["reference_status"] == "to_correct" and "verified_by" not in meta
    assert [c["action"] for c in meta["corrections"]] == ["verified", "saved"]


@pytest.mark.parametrize(
    "bad",
    [
        {"track": "system", "start_ms": 0, "end_ms": 10, "speaker": "A", "text": "x"},
        {"track": "call", "start_ms": 50, "end_ms": 10, "speaker": "A", "text": "x"},
        {"track": "call", "end_ms": 10, "speaker": "A", "text": "x"},
    ],
)
def test_invalid_lines_are_refused(root: Path, bad: dict[str, object]) -> None:
    with pytest.raises(correct.CorrectionError):
        correct.save_reference(root, "s1", {"by": "A", "lines": [bad]}, "u", NOW)


def test_unknown_or_unsafe_sample_ids(root: Path) -> None:
    for sample_id in ("nope", "../s1", "s1/../s1"):
        with pytest.raises(FileNotFoundError):
            correct.sample_detail(root, sample_id)


@pytest.fixture
def server(root: Path) -> str:
    handler = type("H", (correct.Handler,), {"root": root, "machine_user": "test@host"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _get(url: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {})) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), b""


def test_server_serves_audio_ranges_and_only_listed_files(server: str) -> None:
    status, headers, body = _get(f"{server}/audio/s1/audio/call.mp3", {"Range": "bytes=10-19"})
    assert (status, headers["Content-Range"], body) == (
        206,
        "bytes 10-19/1024",
        bytes(range(10, 20)),
    )
    assert _get(f"{server}/audio/s1/meta.json")[0] == 404
    assert _get(f"{server}/audio/s1/drafts/d.json")[0] == 404


def test_server_refuses_other_hosts(server: str) -> None:
    assert _get(f"{server}/api/samples", {"Host": "attacker.example"})[0] == 403


def test_server_save_records_the_machine_user(server: str, root: Path) -> None:
    request = urllib.request.Request(
        f"{server}/api/samples/s1/reference",
        data=json.dumps({"by": "A", "lines": LINES}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request) as r:
        assert r.status == 200
    meta = json.loads((root / "s1" / "meta.json").read_text())
    assert meta["corrections"][-1]["machine_user"] == "test@host"


def test_server_gives_the_coverage_note_for_the_index(server: str) -> None:
    status, _, body = _get(f"{server}/api/coverage")
    assert status == 200
    assert json.loads(body)["note"].startswith("Golden set covers phone calls only (1 call).")


def test_server_gives_the_reference_conventions(server: str) -> None:
    status, _, body = _get(f"{server}/api/conventions")
    assert status == 200
    text = json.loads(body)["markdown"]
    assert "[unclear]" in text and "digits" in text


def test_the_conventions_file_is_tracked_in_git() -> None:
    import subprocess

    ignored = subprocess.run(
        ["git", "check-ignore", "-q", str(correct.CONVENTIONS)], check=False
    ).returncode
    assert correct.CONVENTIONS.exists() and ignored == 1  # 1 = not ignored

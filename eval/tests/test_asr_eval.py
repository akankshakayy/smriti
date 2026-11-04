"""Golden sample files and the runner, with a fake recognizer and diarizer."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

import pytest

from smriti_backend.settings import Settings
from smriti_eval import asr_eval
from smriti_eval.golden import (
    GoldenError,
    check_audio,
    load_all,
    load_sample,
    parse_time,
    sha256_of,
)
from smriti_worker.asr import AsrResult, AsrSegment
from smriti_worker.diarization import SpeakerTurn

AUDIO = b"fake wav bytes"


def make_sample(root: Path, name: str = "seo", status: str = "verified") -> Path:
    path = root / name
    (path / "audio").mkdir(parents=True)
    (path / "audio" / "mic.wav").write_bytes(AUDIO)
    (path / "meta.json").write_text(
        json.dumps(
            {
                "id": name,
                "title": "Pricing review",
                "language": "hi",
                "reference_status": status,
                "tracks": [
                    {
                        "source": "mic",
                        "audio": "audio/mic.wav",
                        "sha256": sha256_of(path / "audio" / "mic.wav"),
                    }
                ],
            }
        )
    )
    (path / "reference_transcript.txt").write_text(
        "# comment\n"
        "[mic 0:00.00-0:04.00] गूगल पे विज्ञापन कितना है\n"
        "[mic 0:05.00-0:10.00] रिपोर्ट दो दिन में तैयार होती है\n",
        encoding="utf-8",
    )
    (path / "reference_turns.tsv").write_text(
        "track\tstart\tend\tspeaker\nmic\t0\t4\tAsha\nmic\t5\t10\tRavi\n"
    )
    return path


def segment(start_ms: int, end_ms: int, text: str) -> AsrSegment:
    return AsrSegment(start_ms, end_ms, text, "hi", -0.2, 0.01)


class FakeTranscriber:
    model_name = "fake-asr:test"

    def transcribe(self, audio: BinaryIO) -> AsrResult:
        assert audio.read() == AUDIO
        # Second line half missed (7-10 s), one word in Roman script, one wrong.
        return AsrResult(
            "hi", 1.0, 10_000,
            [
                segment(0, 4_000, "Google पे विज्ञापन कितना है"),
                segment(5_000, 7_000, "रिपोर्ट दो दिन में"),
            ],
        )  # fmt: skip


class FakeDiarizer:
    model_name = "fake-diarizer:test"

    def diarize(self, audio: BinaryIO) -> list[SpeakerTurn]:
        return [SpeakerTurn(0, 4_000, 0), SpeakerTurn(5_000, 10_000, 0)]  # one voice for two


def test_parse_time() -> None:
    assert parse_time("13.94") == 13_940
    assert parse_time("1:02.5") == 62_500
    assert parse_time("1:00:00") == 3_600_000
    with pytest.raises(GoldenError):
        parse_time("soon")


def test_loads_a_sample(tmp_path: Path) -> None:
    sample = load_sample(make_sample(tmp_path))

    assert (sample.id, sample.language, sample.status) == ("seo", "hi", "verified")
    assert [(ln.start_ms, ln.end_ms) for ln in sample.lines] == [(0, 4_000), (5_000, 10_000)]
    assert [t.speaker for t in sample.turns] == ["Asha", "Ravi"]
    check_audio(sample)


def test_changed_audio_is_refused(tmp_path: Path) -> None:
    path = make_sample(tmp_path)
    (path / "audio" / "mic.wav").write_bytes(b"other audio")
    with pytest.raises(GoldenError, match="checksum"):
        check_audio(load_sample(path))


@pytest.mark.parametrize(
    ("file", "content", "message"),
    [
        ("reference_transcript.txt", "mic 0-1 no brackets\n", "expected"),
        ("reference_transcript.txt", "[system 0-1] wrong track\n", "unknown track"),
        ("reference_turns.tsv", "mic\t2\t1\tA\n", "empty turn"),
    ],
)
def test_malformed_files_name_the_line(
    tmp_path: Path, file: str, content: str, message: str
) -> None:
    path = make_sample(tmp_path)
    (path / file).write_text(content)
    with pytest.raises(GoldenError, match=message):
        load_sample(path)


def test_run_scores_and_stores_results_with_commit(tmp_path: Path) -> None:
    make_sample(tmp_path / "golden")
    samples = load_all(tmp_path / "golden")

    result, path = asr_eval.run(
        samples,
        FakeTranscriber(),
        FakeDiarizer(),
        Settings(),
        results_dir=tmp_path / "results",
        now=lambda: datetime(2026, 11, 3, 12, 0, tzinfo=UTC),
    )

    totals = result["totals"]
    # 12 reference words; "तैयार होती है" missing = 3 deletions; Google/गूगल matches.
    assert totals["reference_words"] == 12
    assert totals["wer"] == pytest.approx(3 / 12, abs=1e-4)
    assert totals["wer_basic"] == pytest.approx(4 / 12, abs=1e-4)  # script counts here
    assert totals["missed_speech_s"] == 3.0  # 7-10 s
    # One voice for two speakers: the best mapping keeps Ravi (5 s), Asha's 4 s are confused.
    assert totals["der"] == pytest.approx(4 / 9, abs=1e-4)
    assert totals["asr_rtf"] is not None
    assert result["config"]["transcriber"] == "fake-asr:test"
    assert "asr_condition_on_previous_text" in result["config"]
    assert result["git"]["commit"]  # this repository
    assert path.name.startswith("20261103T120000Z-")
    assert json.loads(path.read_text())["samples"][0]["id"] == "seo"
    assert "TOTAL" in asr_eval.format_table(result)

"""Meeting clips: window choice and rule 1 (synthetic meetings only)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from smriti_eval import golden_meetings as gm
from smriti_eval.golden_import import DraftLine, GoldenImportError, load_draft


def ln(start_s: float, end_s: float, speaker: str, track: str = "mic") -> DraftLine:
    return DraftLine(track, int(start_s * 1000), int(end_s * 1000), speaker, f"{speaker} words")


def meeting_lines() -> list[DraftLine]:
    lines = []
    # 0-10 min: one speaker talking alone; 10-20 min: three speakers taking turns,
    # with a little overlap.
    for i in range(0, 600, 20):
        lines.append(ln(i, i + 18, "Speaker 1"))
    for i, start in enumerate(range(600, 1200, 10)):
        lines.append(ln(start, start + 11.5, f"Speaker {i % 3 + 1}"))
    return lines


def test_windows_prefer_speakers_and_overlap_and_stay_2_to_5_minutes() -> None:
    windows = gm.pick_windows(meeting_lines(), 2)
    assert len(windows) == 2
    for w in windows:
        assert gm.MIN_CLIP_MS <= w.end_ms - w.start_ms <= gm.MAX_CLIP_MS
        assert w.start_ms >= 600_000 and w.speakers == 3 and w.overlap_ms > 0
    assert windows[0].end_ms <= windows[1].start_ms


def test_in_window_shifts_and_cuts_lines() -> None:
    lines = gm.in_window([ln(5, 15, "A"), ln(30, 40, "B")], 10_000, 35_000)
    assert [(x.start_ms, x.end_ms) for x in lines] == [(0, 5000), (20_000, 25_000)]


def _meeting(tmp_path: Path, provider: str) -> gm.Meeting:
    path = tmp_path / "src"
    (path / "audio").mkdir(parents=True)
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
         "sine=frequency=200:duration=200", "-ar", "16000", str(path / "audio" / "mic.wav")],
        check=True,
    )  # fmt: skip
    lines = [ln(s, s + 9, f"Speaker {i % 3 + 1}") for i, s in enumerate(range(0, 195, 10))]
    tracks = [{"source": "mic", "file": "audio/mic.wav"}]
    meeting_id = "c0ffee00-0000-0000-0000-000000000000"
    return gm.Meeting(meeting_id, path, "Synthetic", "in_room", provider, tracks, lines, "raw")


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_make_clips_writes_a_to_correct_sample_with_the_meeting_draft(tmp_path: Path) -> None:
    meeting = _meeting(tmp_path, "faster_whisper")
    window = gm.Window(20_000, 160_000, 3, 0, 0)
    root = tmp_path / "asr"
    assert gm.make_clips(meeting, 1, set(), root, [window]) == ["meeting-c0ffee00-clip1"]
    sample = root / "meeting-c0ffee00-clip1"
    meta = json.loads((sample / "meta.json").read_text())
    assert meta["reference_status"] == "to_correct" and meta["meeting_type"] == "in_room"
    assert meta["drafted_from"]["conversation_id"] == meeting.id
    assert meta["origin"]["clip_start_ms"] == 20_000
    draft = load_draft(sample / "drafts" / "smriti_faster_whisper.json")
    assert draft.on_prem is True and draft.lines[0].start_ms == 0
    assert all(line.end_ms <= 140_000 for line in draft.lines)


def test_cloud_transcript_of_a_meeting_not_allowed_is_never_used(tmp_path: Path) -> None:
    meeting = gm.Meeting("m1", tmp_path, "t", "online", "sarvam", [], [ln(0, 1, "A")], "raw")
    with pytest.raises(GoldenImportError, match="CLOUD_ALLOWED_RECORDINGS"):
        gm.make_clips(meeting, 1, {"another"}, tmp_path)

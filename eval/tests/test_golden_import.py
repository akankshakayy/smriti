"""Golden imports (plan 4.2.2): synthetic calls only, never real recordings."""

import base64
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from smriti_eval import golden_import as gi
from smriti_eval.golden import load_sample, scorable

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


def line(start: float, end: float, speaker: str, text: str = "haan") -> gi.DraftLine:
    return gi.DraftLine("call", int(start * 1000), int(end * 1000), speaker, text)


def test_overlap_counts_only_two_speakers_at_once() -> None:
    lines = [line(0, 5, "A"), line(4, 8, "B"), line(7.5, 9, "B")]
    assert gi.overlap_ms(lines) == 1000  # 4-5 s; B overlapping B is not overlap
    # Loose phrase ends: trimming 400 ms at each end leaves 4.4-4.6 s.
    assert gi.overlap_ms(lines, trim_ms=400) == 200


def test_language_guess_from_latin_share() -> None:
    assert gi.latin_share(["मैं meeting में हूँ", "ठीक है"]) == pytest.approx(1 / 6, abs=1e-3)
    assert gi.language_from_share(0.2) == "hinglish"
    assert gi.language_from_share(0.02) == "hi"
    assert gi.language_from_share(0.9) == "en"
    assert gi.language_from_share(None) == "unknown"


def test_snr_separates_clean_and_noisy_audio() -> None:
    rng = np.random.default_rng(0)
    t = np.arange(gi.SAMPLE_RATE * 4) / gi.SAMPLE_RATE
    speech = (np.sin(2 * np.pi * 220 * t) * (np.sin(2 * np.pi * 0.5 * t) > 0)).astype(np.float32)
    clean = speech + rng.normal(0, 0.001, t.size).astype(np.float32)
    noisy = speech + rng.normal(0, 0.2, t.size).astype(np.float32)
    assert gi.snr_db(clean) > gi.NOISY_SNR_DB > gi.snr_db(noisy)


def _mp3(path: Path, seconds: float = 3.0) -> bytes:
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
         f"sine=frequency=300:duration={seconds}", "-ar", "16000", str(path)],
        check=True,
    )  # fmt: skip
    return path.read_bytes()


def _bench(tmp_path: Path) -> tuple[Path, Path]:
    bench = tmp_path / "stt_bench"
    for sub in ("audio", "whisper_before", "results/whisper", "results/sarvam"):
        (bench / sub).mkdir(parents=True)
    audio = _mp3(bench / "audio" / "7.mp3")
    (bench / "sizes.txt").write_text(f"7 3.0 1793944260.9 1 {len(audio)}\n")
    live = {
        "id": 7,
        "other_number": "9999999999",
        "orig_name": "Someone(0091999)_x.mp3",
        "duration_sec": 3.0,
        "direction": "outgoing",
        "is_csp_call": 1,
        "transcript": [{"start": 0, "end": 1.5, "text": "नमस्ते सर", "speaker": "rm"}],
    }
    (bench / "whisper_before" / "7.json").write_text(json.dumps(live, ensure_ascii=False))
    voices = [
        {"start": 0.0, "end": 2.5, "text": "hello sir meeting", "voice": "A", "speaker": "rm"},
        {"start": 1.0, "end": 2.9, "text": "हाँ जी", "voice": "B", "speaker": "csp"},
    ]
    for engine in ("whisper", "sarvam"):
        result = {"engine": f"{engine} test", "namer": "a namer", "transcript": voices}
        (bench / "results" / engine / "7.json").write_text(json.dumps(result, ensure_ascii=False))
    page = bench / "compare_share.html"
    b64 = base64.b64encode(audio).decode()
    page.write_text(
        f'<article id="c7"><audio src="data:audio/mpeg;base64,{b64}"></audio>'
        "<section><h3>Sarvam <small>2</small></h3>"
        '<div class="l rm"><b>RM</b> hello sir meeting</div>'
        '<div class="l other"><b>OTHER</b> हाँ जी</div></section></article>',
        encoding="utf-8",
    )
    return bench, page


@needs_ffmpeg
def test_import_sahayak_creates_a_to_correct_sample(tmp_path: Path) -> None:
    bench, page = _bench(tmp_path)
    root = tmp_path / "asr"
    root.mkdir()
    assert gi.import_sahayak(bench, page, root) == ["sahayak-call-7"]
    sample_dir = root / "sahayak-call-7"
    meta = json.loads((sample_dir / "meta.json").read_text())
    assert meta["reference_status"] == "to_correct"
    assert (meta["source"], meta["meeting_type"], meta["speakers"]) == ("sahayak_call", "phone", 2)
    assert meta["roles"] == ["RM", "CSP"]
    # Overlap 1.0-2.5 s; with 400 ms trimmed at each end 1.4-2.1 s: below the 1 s tag.
    assert meta["detected"]["overlap_s"] == pytest.approx(0.7)
    assert "overlap" not in meta["tags"]
    assert meta["language"] == "hinglish"
    assert "identical to the audio embedded" in meta["origin"]["audio"]
    assert "matches the server" in meta["origin"]["audio"]
    # No phone number or caller name is carried over.
    text = (sample_dir / "meta.json").read_text()
    assert "9999999999" not in text and "Someone" not in text
    assert not (sample_dir / "reference_transcript.txt").exists()
    names = {d["name"]: d for d in meta["drafts"]}
    assert set(names) == {"sahayak_live", "groq_whisper_local_voices", "sarvam"}
    assert not any(d["on_prem"] for d in names.values())
    sarvam = gi.load_draft(sample_dir / "drafts" / "sarvam.json")
    assert [ln.speaker for ln in sarvam.lines] == ["A (RM)", "B (CSP)"]
    # Loads, is never scored, and a second import keeps it.
    sample = load_sample(sample_dir)
    assert sample.lines == [] and scorable([sample], include_drafts=True) == []
    assert sample.origin == "sahayak_call" and sample.meeting_type == "phone"
    assert gi.import_sahayak(bench, page, root) == []


class _CloudTranscriber:
    is_cloud = True
    model_name = "cloud:test"


def test_onprem_draft_refuses_a_cloud_recognizer(tmp_path: Path) -> None:
    with pytest.raises(gi.GoldenImportError, match="on-prem only"):
        gi.onprem_draft(tmp_path, _CloudTranscriber(), None)  # type: ignore[arg-type]


def test_write_draft_never_overwrites(tmp_path: Path) -> None:
    (tmp_path / "meta.json").write_text(json.dumps({"id": "x", "drafts": []}))
    draft = gi.Draft("d", "faster_whisper", "m", True, "now", "", [line(0, 1, "A")])
    assert gi.write_draft(tmp_path, draft) is True
    assert gi.write_draft(tmp_path, draft) is False
    meta = json.loads((tmp_path / "meta.json").read_text())
    assert [d["name"] for d in meta["drafts"]] == ["d"]

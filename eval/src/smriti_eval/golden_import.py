"""Golden samples from recordings outside the pipeline's own drafts (plan 4.2).

Each sample starts as "reference_status": "to_correct": the audio, its tags, and
the transcripts recognizers already produced, kept as drafts/<name>.json for the
person who types the reference (`python -m smriti_eval correct`). A draft is
never copied into the reference.

    drafts/<name>.json  {"name", "provider", "model", "on_prem", "produced",
                         "notes", "lines": [{"track", "start_ms", "end_ms",
                         "speaker", "text"}]}

`on_prem` says whether the audio stayed on Eko's machines when the draft was
made. Importing never sends audio anywhere: existing cloud drafts are copied
as they are, and `add_draft` refuses a cloud recognizer.

Tags are detected, not guessed: "overlap" when two speakers of a draft talk at
the same time for at least OVERLAP_TAG_MS in total, "noisy" when the estimated
signal-to-noise ratio is below NOISY_SNR_DB. The measured values are stored next
to the tags (`detected`) and the person correcting can change both.
"""

import base64
import hashlib
import html
import json
import re
import subprocess
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from smriti_worker.asr import Transcriber
    from smriti_worker.diarization import Diarizer

from smriti_eval.golden import DRAFTS_DIR, GOLDEN_DIR, META_FILE, sha256_of

SAMPLE_RATE = 16_000
FRAME_MS = 30
# A speech frame is one of the loudest 10%, the noise floor one of the quietest 10%
# of frames with any signal (digital silence, e.g. a muted line, is left out).
NOISY_SNR_DB = 15.0
OVERLAP_TAG_MS = 1000
# Phrase timestamps (Sarvam) run past the words; this much of each end of a line
# is ignored when counting overlap, so loose boundaries are not counted as overlap.
OVERLAP_TRIM_MS = 400
LATIN_HINGLISH_SHARE = 0.10
SAHAYAK_SITE = "https://indev.eko.in/rm-voice-agent/recordings"


class GoldenImportError(Exception):
    """A golden import cannot go on."""


@dataclass(frozen=True)
class DraftLine:
    track: str
    start_ms: int
    end_ms: int
    speaker: str
    text: str


@dataclass(frozen=True)
class Draft:
    name: str
    provider: str
    model: str
    on_prem: bool
    produced: str
    notes: str
    lines: list[DraftLine]

    def to_json(self) -> dict[str, Any]:
        return {**asdict(self), "lines": [asdict(line) for line in self.lines]}

    def summary(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "provider": self.provider,
            "model": self.model,
            "on_prem": self.on_prem,
            "file": f"{DRAFTS_DIR}/{self.name}.json",
            "lines": len(self.lines),
        }


def load_draft(path: Path) -> Draft:
    data = json.loads(path.read_text(encoding="utf-8"))
    return Draft(
        **{k: data[k] for k in ("name", "provider", "model", "on_prem", "produced", "notes")},
        lines=[DraftLine(**line) for line in data["lines"]],
    )


def write_draft(sample_dir: Path, draft: Draft) -> bool:
    """Write drafts/<name>.json; an existing draft is never overwritten (False)."""
    path = sample_dir / DRAFTS_DIR / f"{draft.name}.json"
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(draft.to_json(), ensure_ascii=False, indent=1), encoding="utf-8")
    meta_path = sample_dir / META_FILE
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["drafts"] = [d for d in meta.get("drafts", []) if d["name"] != draft.name]
    meta["drafts"].append(draft.summary())
    write_meta(sample_dir, meta)
    return True


def write_meta(sample_dir: Path, meta: dict[str, Any]) -> None:
    path = sample_dir / META_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


# --- detection -------------------------------------------------------------


def decode(path: Path, start_s: float | None = None, duration_s: float | None = None) -> np.ndarray:
    """16 kHz mono float32 samples of an audio file (ffmpeg), optionally a part."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error"]
    if start_s is not None:
        cmd += ["-ss", f"{start_s:.3f}"]
    cmd += ["-i", str(path)]
    if duration_s is not None:
        cmd += ["-t", f"{duration_s:.3f}"]
    cmd += ["-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"]
    result = subprocess.run(cmd, capture_output=True, check=False)
    if result.returncode != 0:
        raise GoldenImportError(f"ffmpeg could not decode {path.name}: {result.stderr[-300:]!r}")
    return np.frombuffer(result.stdout, dtype=np.float32)


def snr_db(samples: np.ndarray) -> float | None:
    """Estimated signal-to-noise ratio: loudest vs quietest 10% of 30 ms frames."""
    frame = SAMPLE_RATE * FRAME_MS // 1000
    n = len(samples) // frame
    if n < 20:
        return None
    rms = np.sqrt(np.mean(samples[: n * frame].reshape(n, frame).astype(np.float64) ** 2, axis=1))
    rms = rms[rms > 1e-5]  # digital silence says nothing about noise
    if len(rms) < 20:
        return None
    speech, noise = np.percentile(rms, 90), np.percentile(rms, 10)
    return round(float(20 * np.log10(speech / max(noise, 1e-6))), 1)


def overlap_ms(lines: Iterable[DraftLine], trim_ms: int = 0) -> int:
    """Time during which two or more speakers of one track talk at once (each line
    shortened by `trim_ms` at both ends first)."""
    events: list[tuple[int, int, str]] = []
    for line in lines:
        start, end = line.start_ms + trim_ms, line.end_ms - trim_ms
        if end > start and line.speaker:
            events.append((start, 1, f"{line.track}/{line.speaker}"))
            events.append((end, -1, f"{line.track}/{line.speaker}"))
    events.sort(key=lambda e: (e[0], e[1]))
    active: dict[str, int] = {}
    total, last = 0, None
    for time_ms, delta, speaker in events:
        if last is not None and len([s for s, c in active.items() if c > 0]) >= 2:
            total += time_ms - last
        active[speaker] = active.get(speaker, 0) + delta
        last = time_ms
    return total


_LATIN = re.compile(r"[A-Za-z]")
_WORD = re.compile(r"[\wऀ-ॿ]+")


def latin_share(texts: Iterable[str]) -> float | None:
    words = [w for t in texts for w in _WORD.findall(t) if not w.isdigit()]
    if not words:
        return None
    return round(sum(1 for w in words if _LATIN.search(w)) / len(words), 3)


def language_from_share(share: float | None) -> str:
    if share is None:
        return "unknown"
    if share >= 0.8:
        return "en"
    return "hinglish" if share >= LATIN_HINGLISH_SHARE else "hi"


def detect(
    audio: Sequence[np.ndarray], speaker_draft: Draft | None, language_draft: Draft | None
) -> tuple[list[str], dict[str, Any], str]:
    """Tags, the measurements behind them, and a language guess."""
    snrs = [v for v in (snr_db(a) for a in audio) if v is not None]
    snr = min(snrs) if snrs else None
    overlap = overlap_ms(speaker_draft.lines, OVERLAP_TRIM_MS) if speaker_draft else None
    share = latin_share(line.text for line in language_draft.lines) if language_draft else None
    tags = []
    if snr is not None and snr < NOISY_SNR_DB:
        tags.append("noisy")
    if overlap is not None and overlap >= OVERLAP_TAG_MS:
        tags.append("overlap")
    detected = {
        "snr_db": snr,
        "noisy_below_snr_db": NOISY_SNR_DB,
        "overlap_s": None if overlap is None else round(overlap / 1000, 2),
        "overlap_from": speaker_draft.name if speaker_draft else None,
        "overlap_tag_at_least_s": OVERLAP_TAG_MS / 1000,
        "overlap_line_ends_ignored_s": OVERLAP_TRIM_MS / 1000,
        "latin_word_share": share,
        "language_from": language_draft.name if language_draft else None,
        "method": "golden_import.detect: automatic, check while correcting",
    }
    return tags, detected, language_from_share(share)


# --- Sahayak RM-CSP calls --------------------------------------------------

_ARTICLE = re.compile(r'<article id="c(\d+)">(.*?)</article>', re.S)


def embedded_audio(html_text: str) -> dict[int, bytes]:
    """The audio embedded in compare_share.html, per recording id."""
    found = {}
    for rid, body in _ARTICLE.findall(html_text):
        match = re.search(r"base64,([A-Za-z0-9+/=]+)", body)
        if match:
            found[int(rid)] = base64.b64decode(match.group(1))
    return found


def html_columns(html_text: str) -> dict[int, dict[str, list[tuple[str, str]]]]:
    """Per recording: column title -> [(speaker, text)] as shown in the page."""
    out: dict[int, dict[str, list[tuple[str, str]]]] = {}
    for rid, body in _ARTICLE.findall(html_text):
        columns = {}
        for title, content in re.findall(
            r"<section><h3>(.*?)<small>.*?</h3>(.*?)</section>", body, re.S
        ):
            columns[html.unescape(title).strip()] = [
                (speaker, html.unescape(text))
                for speaker, text in re.findall(r"<b>(\w+)</b> (.*?)</div>", content)
            ]
        out[int(rid)] = columns
    return out


def _role(value: str | None) -> str:
    return {"rm": "RM", "csp": "CSP", "other": "OTHER"}.get((value or "").lower(), "UNKNOWN")


def _lines(items: list[dict[str, Any]], speaker_key: str) -> list[DraftLine]:
    return [
        DraftLine(
            "call",
            round(float(item["start"]) * 1000),
            round(float(item["end"]) * 1000),
            str(item.get(speaker_key) or "?"),
            str(item["text"]).strip(),
        )
        for item in items
        if str(item.get("text", "")).strip()
    ]


def sahayak_drafts(bench: Path, rid: int) -> dict[str, Draft]:
    """The three transcripts compare_share.html shows, from the files it was built from."""
    live = json.loads((bench / "whisper_before" / f"{rid}.json").read_text(encoding="utf-8"))
    whisper = json.loads((bench / "results" / "whisper" / f"{rid}.json").read_text("utf-8"))
    sarvam = json.loads((bench / "results" / "sarvam" / f"{rid}.json").read_text("utf-8"))
    produced = "2026-11-20, eko-rm-voice-agent evals/stt_bench.py (stored in data/stt_bench)"
    namer = whisper.get("namer") or "an LLM"
    return {
        "sahayak_live": Draft(
            "sahayak_live",
            "groq",
            "whisper-large-v3-turbo (Groq; the live Sahayak site)",
            False,
            "the live Sahayak site's transcript, saved before the A/B test (2026-11-20)",
            "Cloud (Groq). RM/CSP roles from the live site.",
            [
                DraftLine(d.track, d.start_ms, d.end_ms, _role(d.speaker), d.text)
                for d in _lines(live["transcript"], "speaker")
            ],
        ),
        "groq_whisper_local_voices": Draft(
            "groq_whisper_local_voices",
            "groq",
            str(whisper.get("engine")),
            False,
            produced,
            f"Cloud (Groq Whisper); voices by the local voice model; roles named by {namer} "
            "(cloud). Speaker = voice letter, role in brackets.",
            _voice_lines(whisper["transcript"]),
        ),
        "sarvam": Draft(
            "sarvam",
            "sarvam",
            str(sarvam.get("engine")),
            False,
            produced,
            f"Cloud (Sarvam). Roles named by {namer} (cloud). Speaker = voice letter, role in "
            "brackets. Not re-sent: copied from the stored result.",
            _voice_lines(sarvam["transcript"]),
        ),
    }


def _voice_lines(items: list[dict[str, Any]]) -> list[DraftLine]:
    return [
        DraftLine(
            "call",
            round(float(i["start"]) * 1000),
            round(float(i["end"]) * 1000),
            f"{i.get('voice') or '?'} ({_role(i.get('speaker'))})",
            str(i["text"]).strip(),
        )
        for i in items
        if str(i.get("text", "")).strip()
    ]


def _server_sizes(bench: Path) -> dict[int, int]:
    sizes = {}
    path = bench / "sizes.txt"
    if path.exists():
        for row in path.read_text().splitlines():
            fields = row.split()
            if len(fields) >= 5 and fields[0].isdigit():
                sizes[int(fields[0])] = int(fields[4])
    return sizes


def import_sahayak(
    bench: Path, html_path: Path, root: Path = GOLDEN_DIR, ids: Sequence[int] | None = None
) -> list[str]:
    """One to_correct sample per call in compare_share.html; existing ones are kept."""
    html_text = html_path.read_text(encoding="utf-8")
    embedded = embedded_audio(html_text)
    columns = html_columns(html_text)
    sizes = _server_sizes(bench)
    created = []
    for rid in ids or sorted(embedded):
        sample_dir = root / f"sahayak-call-{rid}"
        if (sample_dir / META_FILE).exists():
            continue
        original = bench / "audio" / f"{rid}.mp3"
        embedded_sha = hashlib.sha256(embedded[rid]).hexdigest() if rid in embedded else None
        info = json.loads((bench / "whisper_before" / f"{rid}.json").read_text("utf-8"))
        if original.exists():
            audio_bytes_note = (
                "original recording as stored on the Sahayak server: downloaded by "
                "evals/stt_bench.py; size matches the server's listing"
                if sizes.get(rid) == original.stat().st_size
                else "local copy from evals/stt_bench.py; size not checked against the server"
            )
            if embedded_sha and embedded_sha == sha256_of(original):
                audio_bytes_note += "; identical to the audio embedded in compare_share.html"
            source_bytes = original.read_bytes()
        elif rid in embedded:
            audio_bytes_note = (
                "extracted from compare_share.html: may be re-compressed, not checked "
                "against the original"
            )
            source_bytes = embedded[rid]
        else:
            raise GoldenImportError(f"call {rid}: no audio")
        drafts = sahayak_drafts(bench, rid)
        notes = []
        shown = [t for _, t in columns.get(rid, {}).get("Sarvam", [])]
        if shown and shown != [line.text for line in drafts["sarvam"].lines]:
            notes.append(
                "compare_share.html shows fewer Sarvam lines than the stored result; the "
                "draft keeps the stored result (all lines)."
            )
        (sample_dir / "audio").mkdir(parents=True)
        audio = sample_dir / "audio" / "call.mp3"
        audio.write_bytes(source_bytes)
        samples = decode(audio)
        tags, detected, language = detect([samples], drafts["sarvam"], drafts["sarvam"])
        meta = {
            "id": sample_dir.name,
            "title": f"Sahayak call #{rid}",
            "source": "sahayak_call",
            "meeting_type": "phone",
            "language": language,
            "speakers": 2,
            "roles": ["RM", "CSP"],
            "tags": tags,
            "detected": detected,
            "reference_status": "to_correct",
            "tracks": [{"source": "call", "audio": "audio/call.mp3", "sha256": sha256_of(audio)}],
            "origin": {
                "sahayak_recording_id": rid,
                "url": f"{SAHAYAK_SITE}#{rid}",
                "audio": audio_bytes_note,
                "duration_s": info.get("duration_sec"),
                "direction": info.get("direction"),
                "csp_call_per_sahayak": bool(info.get("is_csp_call")),
            },
            "drafts": [],
            "corrections": [],
            "notes": " ".join(notes),
            "imported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        write_meta(sample_dir, meta)
        for draft in drafts.values():
            write_draft(sample_dir, draft)
        created.append(sample_dir.name)
    return created


# --- on-prem drafts ----------------------------------------------------------


def _speaker_of(start_ms: int, end_ms: int, turns: Sequence[Any]) -> str:
    best, best_ms = "?", 0
    for turn in turns:
        shared = min(end_ms, turn.end_ms) - max(start_ms, turn.start_ms)
        if shared > best_ms:
            best, best_ms = f"Speaker {turn.speaker + 1}", shared
    return best


def onprem_draft(
    sample_dir: Path,
    transcriber: "Transcriber",
    diarizer: "Diarizer | None",
    name: str | None = None,
) -> Draft:
    """A draft from a recognizer running on Eko's machines (refuses a cloud one:
    importing must never send golden audio out). Speakers from the diarizer."""
    if getattr(transcriber, "is_cloud", False):
        raise GoldenImportError(
            f"{transcriber.model_name} is a cloud recognizer: golden drafts are made on-prem only"
        )
    meta = json.loads((sample_dir / META_FILE).read_text(encoding="utf-8"))
    provider = str(getattr(transcriber, "provider", "faster_whisper"))
    lines: list[DraftLine] = []
    for track in meta["tracks"]:
        audio = sample_dir / track["audio"]
        with audio.open("rb") as f:
            result = transcriber.transcribe(f)
        with audio.open("rb") as f:
            turns = diarizer.diarize(f) if diarizer else []
        lines += [
            DraftLine(
                track["source"],
                seg.start_ms,
                seg.end_ms,
                _speaker_of(seg.start_ms, seg.end_ms, turns),
                seg.text.strip(),
            )
            for seg in sorted(result.segments, key=lambda s: s.start_ms)
            if seg.text.strip()
        ]
    model = transcriber.model_name + (f" + {diarizer.model_name}" if diarizer else "")
    return Draft(
        name or provider,
        provider,
        model,
        True,
        f"{datetime.now(UTC).date().isoformat()}, python -m smriti_eval golden-draft (on-prem)",
        "On-prem: the audio did not leave Eko's machines. Speakers are anonymous diarizer labels.",
        lines,
    )

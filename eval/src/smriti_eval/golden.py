"""The transcription golden set: eval/golden/asr/<sample>/.

    meta.json                  what the sample is (see SampleMeta), its tracks and audio checksums
    audio/<track>.<ext>        the recording, one file per track (mic, system)
    reference_transcript.txt   what was said, one utterance per line:
                                   [mic 0:13.94-0:43.06] text as spoken
    reference_turns.tsv        who spoke when, per track (tab-separated, seconds):
                                   track  start  end  speaker

Times are seconds ("13.94") or m:ss.ss ("0:13.94"). Lines starting with # are
comments. Speaker names in reference_turns.tsv are any labels you like (they
are matched to the diarizer's anonymous ones for scoring), but stay consistent
within a track.

A sample whose meta.json says "reference_status": "draft" was generated from
the pipeline's own output and has not been corrected by a person yet. Drafts are
left out of scoring (a model graded against its own output scores perfectly)
unless asked for explicitly.

"reference_status": "to_correct" means nobody has typed the reference yet (it may
be missing or partial): never scored. Such samples carry the recognizers' outputs
as drafts/<name>.json for the person typing the reference to compare against
(`python -m smriti_eval correct`), never as the reference itself.

Tracks: "mic" and "system" for Smriti meetings, "call" for a phone call recorded
as one mixed file (both people on it).
"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

GOLDEN_DIR = Path(__file__).resolve().parents[2] / "golden" / "asr"
TRANSCRIPT_FILE = "reference_transcript.txt"
TURNS_FILE = "reference_turns.tsv"
META_FILE = "meta.json"
STATUSES = ("to_correct", "draft", "verified")
SOURCES = ("mic", "system", "call")
DRAFTS_DIR = "drafts"


class GoldenError(Exception):
    """A golden sample is malformed."""


@dataclass(frozen=True)
class Track:
    source: str  # "mic" | "system" | "call"
    audio: Path
    sha256: str


@dataclass(frozen=True)
class Line:
    source: str
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class Turn:
    source: str
    start_ms: int
    end_ms: int
    speaker: str


@dataclass(frozen=True)
class Sample:
    id: str
    path: Path
    title: str
    language: str  # "hi" | "en" | "hinglish" | ...
    status: str
    tracks: list[Track]
    lines: list[Line]
    turns: list[Turn]
    # The Smriti meeting it was drafted from (meta.json drafted_from), if known: a
    # cloud recognizer may only score samples whose meeting is approved (rule 1).
    conversation_id: str | None = None
    meeting_type: str = "unknown"  # "online" | "in_room" | "phone"
    # Where the recording came from ("smriti_meeting", "sahayak_call") and its tags
    # ("noisy", "overlap"), for reading scores by kind of audio.
    origin: str = "unknown"
    tags: tuple[str, ...] = ()

    def text(self, source: str) -> str:
        return " ".join(line.text for line in self.lines if line.source == source)


def parse_time(value: str) -> int:
    """Milliseconds from "13.94", "0:13.94" or "1:02:03.5"."""
    parts = value.strip().split(":")
    try:
        seconds = 0.0
        for part in parts:
            seconds = seconds * 60 + float(part)
    except ValueError as exc:
        raise GoldenError(f"not a time: {value!r}") from exc
    return round(seconds * 1000)


def format_time(ms: int) -> str:
    minutes, seconds = divmod(ms / 1000, 60)
    return f"{int(minutes)}:{seconds:05.2f}"


_LINE = re.compile(r"^\[(\w+)\s+([\d:.]+)\s*-\s*([\d:.]+)\]\s*(.*)$")


def parse_transcript(text: str, sources: set[str]) -> list[Line]:
    lines: list[Line] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        match = _LINE.match(raw.strip())
        if not match:
            raise GoldenError(f"{TRANSCRIPT_FILE}:{number}: expected '[track start-end] text'")
        source, start, end, words = match.groups()
        if source not in sources:
            raise GoldenError(f"{TRANSCRIPT_FILE}:{number}: unknown track {source!r}")
        line = Line(source, parse_time(start), parse_time(end), words.strip())
        if line.end_ms < line.start_ms:
            raise GoldenError(f"{TRANSCRIPT_FILE}:{number}: ends before it starts")
        lines.append(line)
    return lines


def parse_turns(text: str, sources: set[str]) -> list[Turn]:
    turns: list[Turn] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        fields = raw.rstrip("\n").split("\t")
        if fields[:3] == ["track", "start", "end"]:
            continue  # header
        if len(fields) != 4:
            raise GoldenError(f"{TURNS_FILE}:{number}: expected track, start, end, speaker")
        source, start, end, speaker = (f.strip() for f in fields)
        if source not in sources:
            raise GoldenError(f"{TURNS_FILE}:{number}: unknown track {source!r}")
        turn = Turn(source, parse_time(start), parse_time(end), speaker)
        if turn.end_ms <= turn.start_ms or not speaker:
            raise GoldenError(f"{TURNS_FILE}:{number}: empty turn or no speaker")
        turns.append(turn)
    return turns


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def load_sample(path: Path) -> Sample:
    try:
        meta = json.loads((path / META_FILE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GoldenError(f"{path.name}: unreadable {META_FILE}: {exc}") from exc
    status = meta.get("reference_status")
    if status not in STATUSES:
        raise GoldenError(f"{path.name}: reference_status must be one of {STATUSES}")
    tracks = [Track(t["source"], path / t["audio"], t["sha256"]) for t in meta.get("tracks", [])]
    if not tracks:
        raise GoldenError(f"{path.name}: no tracks in {META_FILE}")
    for track in tracks:
        if track.source not in SOURCES:
            raise GoldenError(f"{path.name}: unknown track {track.source!r}")
    sources = {t.source for t in tracks}
    transcript = path / TRANSCRIPT_FILE
    turns = path / TURNS_FILE
    return Sample(
        id=meta.get("id", path.name),
        path=path,
        title=meta.get("title", path.name),
        language=meta.get("language", "unknown"),
        status=status,
        tracks=tracks,
        # A reference nobody has typed yet is simply empty (to_correct only).
        lines=parse_transcript(transcript.read_text(encoding="utf-8"), sources)
        if transcript.exists() or status != "to_correct"
        else [],
        turns=parse_turns(turns.read_text(encoding="utf-8"), sources) if turns.exists() else [],
        conversation_id=(meta.get("drafted_from") or {}).get("conversation_id"),
        meeting_type=meta.get("meeting_type") or "unknown",
        origin=meta.get("source") or "smriti_meeting",
        tags=tuple(meta.get("tags") or ()),
    )


def check_audio(sample: Sample) -> None:
    for track in sample.tracks:
        if not track.audio.exists():
            raise GoldenError(f"{sample.id}: missing audio {track.audio.name}")
        if sha256_of(track.audio) != track.sha256:
            raise GoldenError(f"{sample.id}: {track.audio.name} does not match its checksum")


def scorable(samples: list[Sample], include_drafts: bool = False) -> list[Sample]:
    """Verified samples (plus drafts if asked for); to_correct ones never."""
    allowed = {"verified", "draft"} if include_drafts else {"verified"}
    return [s for s in samples if s.status in allowed]


def load_all(root: Path = GOLDEN_DIR) -> list[Sample]:
    return [load_sample(p) for p in sorted(root.iterdir()) if (p / META_FILE).exists()]

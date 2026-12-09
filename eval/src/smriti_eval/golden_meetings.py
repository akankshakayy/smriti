"""Golden clips cut from Smriti meetings (plan 4.2.2).

Two steps:

1. `fetch` (run by a person with access, `make golden-fetch`): logs in to a
   Smriti API as that person (password typed at the prompt, never stored),
   downloads each meeting's tracks and current transcript version into
   eval/golden/sources/<conversation id>/ (never in git: .gitignore). Every read
   is audited by the API as usual. Nothing is sent anywhere else.
2. `make_clips`: picks 2-5 minute windows with the most speakers and overlap,
   cuts every track at the same times (16 kHz mono WAV), and writes each clip as
   a to_correct golden sample with the meeting's transcript as a draft.

Rule 1: the meeting's own transcript is copied as a draft as it is. A cloud
(Sarvam) transcript is kept only for meetings in CLOUD_ALLOWED_RECORDINGS (no
other meeting should have one); no audio is sent anywhere by this module.
"""

import getpass
import json
import subprocess
import urllib.error
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from smriti_eval.golden import GOLDEN_DIR, META_FILE, format_time, sha256_of
from smriti_eval.golden_import import (
    OVERLAP_TRIM_MS,
    Draft,
    DraftLine,
    GoldenImportError,
    decode,
    detect,
    overlap_ms,
    write_draft,
    write_meta,
)

SOURCES_DIR = GOLDEN_DIR.parent / "sources"
DEFAULT_API = "https://indev.eko.in/smriti/api"
CLOUD_PROVIDERS = {"sarvam"}
MIN_CLIP_MS = 120_000
MAX_CLIP_MS = 300_000
TARGET_CLIP_MS = 210_000
STEP_MS = 15_000
# A speaker counts in a clip with at least this much speech in it.
SPEAKER_MIN_MS = 3_000


# --- fetch -------------------------------------------------------------------


class Api:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.token: str | None = None

    def _request(self, path: str, body: dict[str, Any] | None = None) -> urllib.request.Request:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if self.token:
            request.add_header("Authorization", f"Bearer {self.token}")
        return request

    def login(self, username: str, password: str) -> None:
        with urllib.request.urlopen(
            self._request("/auth/login", {"username": username, "password": password}), timeout=30
        ) as response:
            self.token = json.load(response)["access_token"]

    def use_session(self, refresh_token: str) -> None:
        """Sign in with the web app's session (its refresh token, from the browser's
        session storage `smriti.refresh`) instead of a password. The token is rotated,
        so that browser tab is signed out afterwards."""
        with urllib.request.urlopen(
            self._request("/auth/refresh", {"refresh_token": refresh_token.strip().strip('"')}),
            timeout=30,
        ) as response:
            self.token = json.load(response)["access_token"]

    def get(self, path: str) -> Any:  # noqa: ANN401 - JSON
        with urllib.request.urlopen(self._request(path), timeout=120) as response:
            return json.load(response)

    def download(self, path: str, target: Path) -> None:
        tmp = target.with_suffix(target.suffix + ".part")
        request = self._request(path)
        with urllib.request.urlopen(request, timeout=600) as response, tmp.open("wb") as f:
            while block := response.read(1 << 20):
                f.write(block)
        tmp.replace(target)


_EXT = {"audio/wav": ".wav", "audio/x-wav": ".wav", "audio/webm": ".webm", "audio/ogg": ".ogg"}
_EXT |= {"audio/mpeg": ".mp3", "audio/mp4": ".m4a", "video/webm": ".webm"}


def _ext(track: dict[str, Any]) -> str:
    content_type = str(track.get("content_type", "")).split(";")[0].strip()
    name = str(track.get("original_filename") or "")
    return _EXT.get(content_type) or (Path(name).suffix if Path(name).suffix else ".bin")


def fetch_meeting(api: Api, conversation_id: str, root: Path = SOURCES_DIR) -> Path:
    """Download one meeting's tracks and current transcript (existing files are kept)."""
    target = root / conversation_id
    (target / "audio").mkdir(parents=True, exist_ok=True)
    conversation = api.get(f"/conversations/{conversation_id}")
    tracks = api.get(f"/conversations/{conversation_id}/tracks")
    for track in tracks:
        path = target / "audio" / f"{track['source']}{_ext(track)}"
        if not path.exists():
            api.download(f"/conversations/{conversation_id}/tracks/{track['source']}/audio", path)
        if sha256_of(path) != track["sha256"]:
            raise GoldenImportError(f"{conversation_id}: {path.name} does not match its checksum")
        track["file"] = f"audio/{path.name}"
    try:
        segments, view = api.get(f"/conversations/{conversation_id}/segments?view=raw"), "raw"
    except urllib.error.HTTPError as exc:
        if exc.code != 403:
            raise
        segments, view = api.get(f"/conversations/{conversation_id}/segments"), "redacted"
    (target / "segments.json").write_text(
        json.dumps({"view": view, "segments": segments}, ensure_ascii=False), encoding="utf-8"
    )
    (target / "conversation.json").write_text(
        json.dumps(
            {
                "conversation": conversation,
                "tracks": tracks,
                "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "api": api.base,
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    return target


def largest_in_room(api: Api, minimum_bytes: int = 20_000_000) -> list[str]:
    """In-room meetings whose mic track is at least `minimum_bytes`, largest first."""
    found = []
    for conversation in api.get("/conversations"):
        if conversation["meeting_type"] != "in_room" or not conversation.get("has_transcript"):
            continue
        tracks = api.get(f"/conversations/{conversation['id']}/tracks")
        size = sum(t["size_bytes"] for t in tracks)
        if size >= minimum_bytes:
            found.append((size, conversation["id"]))
    return [cid for _, cid in sorted(found, reverse=True)]


def fetch(
    api_base: str,
    conversation_ids: Sequence[str],
    find_longest_in_room: bool,
    root: Path = SOURCES_DIR,
) -> list[Path]:
    api = Api(api_base)
    username = input(f"Smriti username at {api.base}: ").strip()
    api.login(username, getpass.getpass("password (not shown, not stored): "))
    ids = list(conversation_ids)
    if find_longest_in_room:
        longest = largest_in_room(api)
        if not longest:
            print("no long in-room meeting with a transcript is visible to you")
        else:
            print(f"longest in-room meeting: {longest[0]}")
            ids.append(longest[0])
    fetched = []
    for cid in dict.fromkeys(ids):
        try:
            fetched.append(fetch_meeting(api, cid, root))
            print(f"fetched {cid}")
        except urllib.error.HTTPError as exc:
            print(f"{cid}: HTTP {exc.code} (no access, or not found)")
    return fetched


# --- clips -------------------------------------------------------------------


@dataclass(frozen=True)
class Meeting:
    id: str
    path: Path
    title: str
    meeting_type: str
    provider: str
    tracks: list[dict[str, Any]]
    lines: list[DraftLine]  # whole meeting, ms from its start
    view: str


def load_meeting(path: Path) -> Meeting:
    info = json.loads((path / "conversation.json").read_text(encoding="utf-8"))
    segments = json.loads((path / "segments.json").read_text(encoding="utf-8"))
    conversation = info["conversation"]
    return Meeting(
        id=str(conversation["id"]),
        path=path,
        title=str(conversation["title"]),
        meeting_type=str(conversation["meeting_type"]),
        provider=str(conversation.get("transcribed_with") or "unknown"),
        tracks=info["tracks"],
        lines=[
            DraftLine(
                str(s["source"] or "mic"),
                int(s["start_ms"]),
                int(s["end_ms"]),
                str(s["speaker_label"] or "?"),
                str(s["text"]).strip(),
            )
            for s in sorted(segments["segments"], key=lambda s: s["start_ms"])
            if str(s["text"]).strip()
        ],
        view=str(segments["view"]),
    )


@dataclass(frozen=True)
class Window:
    start_ms: int
    end_ms: int
    speakers: int
    overlap_ms: int
    speech_ms: int

    @property
    def score(self) -> tuple[int, int, int]:
        return (min(self.speakers, 6), self.overlap_ms, self.speech_ms)


def in_window(lines: Sequence[DraftLine], start_ms: int, end_ms: int) -> list[DraftLine]:
    """Lines inside the window, cut to it and shifted to start at 0."""
    return [
        DraftLine(
            line.track,
            max(line.start_ms, start_ms) - start_ms,
            min(line.end_ms, end_ms) - start_ms,
            line.speaker,
            line.text,
        )
        for line in lines
        if line.end_ms > start_ms and line.start_ms < end_ms
    ]


def speaker_count(lines: Sequence[DraftLine]) -> int:
    speech: dict[str, int] = {}
    for line in lines:
        key = f"{line.track}/{line.speaker}"
        speech[key] = speech.get(key, 0) + line.end_ms - line.start_ms
    return sum(1 for ms in speech.values() if ms >= SPEAKER_MIN_MS)


def candidate_windows(lines: Sequence[DraftLine]) -> list[Window]:
    """Windows that start at a line's start and end at a line's end, 2-5 minutes,
    as close to TARGET_CLIP_MS as the lines allow (clips never cut a line in two
    at their edges)."""
    starts = sorted({line.start_ms for line in lines})
    ends = sorted({line.end_ms for line in lines})
    windows = []
    last = -STEP_MS
    for start in starts:
        if start - last < STEP_MS:
            continue
        last = start
        fitting = [e for e in ends if MIN_CLIP_MS <= e - start <= MAX_CLIP_MS]
        if not fitting:
            continue
        end = min(fitting, key=lambda e: abs(e - start - TARGET_CLIP_MS))
        # A line running past the end would be cut: end before it instead, if possible.
        crossing = [ln for ln in lines if ln.start_ms < end < ln.end_ms]
        if crossing:
            earlier = [e for e in fitting if e <= min(ln.start_ms for ln in crossing)]
            if earlier:
                end = max(earlier)
        inside = in_window(lines, start, end)
        windows.append(
            Window(
                start,
                end,
                speaker_count(inside),
                overlap_ms(inside, OVERLAP_TRIM_MS),
                sum(ln.end_ms - ln.start_ms for ln in inside),
            )
        )
    return windows


def pick_windows(lines: Sequence[DraftLine], count: int) -> list[Window]:
    """The `count` best windows that do not overlap each other, in time order."""
    chosen: list[Window] = []
    for window in sorted(candidate_windows(lines), key=lambda w: w.score, reverse=True):
        if len(chosen) == count:
            break
        if all(window.end_ms <= c.start_ms or window.start_ms >= c.end_ms for c in chosen):
            chosen.append(window)
    return sorted(chosen, key=lambda w: w.start_ms)


def cut(source: Path, target: Path, start_ms: int, end_ms: int) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-ss",
            f"{start_ms / 1000:.3f}",
            "-i",
            str(source),
            "-t",
            f"{(end_ms - start_ms) / 1000:.3f}",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(target),
        ],  # fmt: skip
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise GoldenImportError(f"ffmpeg could not cut {source.name}: {result.stderr[-300:]!r}")


def make_clips(
    meeting: Meeting,
    count: int,
    allowed_cloud: set[str],
    root: Path = GOLDEN_DIR,
    windows: Sequence[Window] | None = None,
) -> list[str]:
    cloud = meeting.provider in CLOUD_PROVIDERS
    if cloud and meeting.id not in allowed_cloud:
        raise GoldenImportError(
            f"{meeting.id} was transcribed by {meeting.provider} but is not in "
            "CLOUD_ALLOWED_RECORDINGS: its transcript is not used as a draft"
        )
    created = []
    for n, window in enumerate(windows or pick_windows(meeting.lines, count), start=1):
        sample_dir = root / f"meeting-{meeting.id[:8]}-clip{n}"
        if (sample_dir / META_FILE).exists():
            continue
        tracks = []
        audio = []
        for track in meeting.tracks:
            target = sample_dir / "audio" / f"{track['source']}.wav"
            cut(meeting.path / track["file"], target, window.start_ms, window.end_ms)
            tracks.append(
                {
                    "source": track["source"],
                    "audio": f"audio/{target.name}",
                    "sha256": sha256_of(target),
                }
            )
            audio.append(decode(target))
        lines = in_window(meeting.lines, window.start_ms, window.end_ms)
        span = f"{format_time(window.start_ms)}-{format_time(window.end_ms)}"
        draft = Draft(
            f"smriti_{meeting.provider}",
            meeting.provider,
            f"Smriti's current transcript version ({meeting.provider}, diarized)",
            not cloud,
            f"Smriti server, fetched {datetime.now(UTC).date().isoformat()} ({meeting.view} view)",
            ("Cloud (allow-listed meeting); not re-sent. " if cloud else "On-prem. ")
            + "Speaker labels are Smriti's anonymous diarizer labels ('Me' = the recorder).",
            lines,
        )
        tags, detected, language = detect(audio, draft, draft)
        meta = {
            "id": sample_dir.name,
            "title": f"{meeting.title} [{span}]",
            "source": "smriti_meeting",
            "meeting_type": meeting.meeting_type,
            "language": language,
            "speakers": window.speakers,
            "roles": [],
            "tags": tags,
            "detected": {**detected, "speakers_from": draft.name},
            "reference_status": "to_correct",
            "tracks": tracks,
            "drafted_from": {
                "conversation_id": meeting.id,
                "transcript_provider": meeting.provider,
            },
            "origin": {
                "conversation_id": meeting.id,
                "clip_start_ms": window.start_ms,
                "clip_end_ms": window.end_ms,
                "audio": "cut from the meeting's stored tracks, re-encoded to 16 kHz mono WAV",
            },
            "drafts": [],
            "corrections": [],
            "notes": "",
            "imported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        write_meta(sample_dir, meta)
        write_draft(sample_dir, draft)
        created.append(sample_dir.name)
    return created

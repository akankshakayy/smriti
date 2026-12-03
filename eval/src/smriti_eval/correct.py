"""Correction page for golden samples: `python -m smriti_eval correct` (make golden-correct).

A small local server (127.0.0.1 only) with one page per sample: the audio, every
draft side by side, and an editor in which the person types the reference
transcript. The editor starts empty (or, if asked, with a timing skeleton from a
draft: times only, no words and no speakers), so a draft is never accepted by
not editing it.

Saving writes reference_transcript.txt and reference_turns.tsv (both checked by
the same parsers the scorer uses) and appends an entry to meta.json
"corrections": who (the name typed on the page, and the machine user), when
(UTC), what (save / verify) and how much. Saving leaves the sample to_correct;
only "Save and mark verified" makes it count in scores (verified_by,
verified_at). Editing a verified sample and saving without verifying again puts
it back to to_correct.

Disagreements (plan 10.27): the passages where Indic-Transcribe and Sarvam disagree
most (`python -m smriti_eval sarvam-reference`) are listed with their times; each
can be played and marked: Indic right, Sarvam right, both wrong or both right (who
and when are kept in the sample's disagreements.json).
"""

import getpass
import json
import mimetypes
import re
import socket
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from smriti_eval.coverage import coverage
from smriti_eval.golden import (
    GOLDEN_DIR,
    META_FILE,
    SOURCES,
    TRANSCRIPT_FILE,
    TURNS_FILE,
    GoldenError,
    format_time,
    parse_transcript,
    parse_turns,
)
from smriti_eval.golden_import import write_meta
from smriti_eval.sarvam_reference import DISAGREEMENTS_FILE, judge

PAGE = Path(__file__).with_name("correct_page.html")
# How to write a reference; shown in a panel on every page.
CONVENTIONS = GOLDEN_DIR.parent / "CONVENTIONS.md"
SAMPLE_ID = re.compile(r"^[A-Za-z0-9_-]+$")
LANGUAGES = ("hi", "hinglish", "en", "bn", "other")
TAGS = ("noisy", "overlap")
MAX_BODY = 5_000_000
LOCAL_HOSTS = {"127.0.0.1", "localhost"}
# The page is one self-contained file: nothing loads from anywhere else.
CSP = "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; media-src 'self'"


class CorrectionError(Exception):
    """The submitted reference is not valid."""


def _sample_dir(root: Path, sample_id: str) -> Path:
    if not SAMPLE_ID.match(sample_id) or not (root / sample_id / META_FILE).exists():
        raise FileNotFoundError(sample_id)
    return root / sample_id


def _meta(sample_dir: Path) -> dict[str, Any]:
    return json.loads((sample_dir / META_FILE).read_text(encoding="utf-8"))


def list_samples(root: Path) -> list[dict[str, Any]]:
    out = []
    for path in sorted(p for p in root.iterdir() if (p / META_FILE).exists()):
        meta = _meta(path)
        corrections = meta.get("corrections") or []
        out.append(
            {
                "id": meta.get("id", path.name),
                "title": meta.get("title", path.name),
                "status": meta.get("reference_status"),
                "source": meta.get("source", "smriti_meeting"),
                "meeting_type": meta.get("meeting_type"),
                "language": meta.get("language"),
                "tags": meta.get("tags", []),
                "drafts": len(meta.get("drafts", [])),
                "last_correction": corrections[-1] if corrections else None,
            }
        )
    return out


def _reference_lines(sample_dir: Path, sources: set[str]) -> list[dict[str, Any]]:
    """The saved reference, each line with the speaker of the turn that matches it."""
    transcript = sample_dir / TRANSCRIPT_FILE
    if not transcript.exists():
        return []
    lines = parse_transcript(transcript.read_text(encoding="utf-8"), sources)
    turns_path = sample_dir / TURNS_FILE
    turns = (
        parse_turns(turns_path.read_text(encoding="utf-8"), sources) if turns_path.exists() else []
    )
    by_time = {(t.source, t.start_ms, t.end_ms): t.speaker for t in turns}
    return [
        {
            "track": line.source,
            "start_ms": line.start_ms,
            "end_ms": line.end_ms,
            "speaker": by_time.get((line.source, line.start_ms, line.end_ms), ""),
            "text": line.text,
        }
        for line in lines
    ]


def sample_detail(root: Path, sample_id: str) -> dict[str, Any]:
    sample_dir = _sample_dir(root, sample_id)
    meta = _meta(sample_dir)
    sources = {t["source"] for t in meta["tracks"]}
    drafts = []
    for entry in meta.get("drafts", []):
        path = sample_dir / entry["file"]
        if path.exists():
            drafts.append(json.loads(path.read_text(encoding="utf-8")))
    return {
        "meta": meta,
        "drafts": drafts,
        "reference": _reference_lines(sample_dir, sources),
        "disagreements": _disagreements(sample_dir),
        "languages": LANGUAGES,
        "tag_choices": TAGS,
    }


def _disagreements(sample_dir: Path) -> dict[str, Any] | None:
    path = sample_dir / DISAGREEMENTS_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _clean_text(value: object) -> str:
    return " ".join(str(value or "").split())


def save_reference(
    root: Path, sample_id: str, body: dict[str, Any], machine_user: str, now: datetime
) -> dict[str, Any]:
    """Write the reference typed on the page; returns the updated meta."""
    sample_dir = _sample_dir(root, sample_id)
    meta = _meta(sample_dir)
    by = _clean_text(body.get("by"))
    if not by:
        raise CorrectionError("type your name first: every save records who corrected it")
    sources = {t["source"] for t in meta["tracks"]}
    verify = bool(body.get("verify"))
    lines = []
    for n, raw in enumerate(body.get("lines") or [], start=1):
        track = str(raw.get("track") or "")
        if track not in sources or track not in SOURCES:
            raise CorrectionError(f"line {n}: unknown track {track!r}")
        try:
            start, end = int(raw["start_ms"]), int(raw["end_ms"])
        except (KeyError, TypeError, ValueError):
            raise CorrectionError(f"line {n}: start and end are needed") from None
        if start < 0 or end <= start:
            raise CorrectionError(f"line {n}: must end after it starts")
        text, speaker = _clean_text(raw.get("text")), _clean_text(raw.get("speaker"))
        if "\t" in speaker:
            raise CorrectionError(f"line {n}: speaker cannot contain a tab")
        if verify and (not text or not speaker):
            raise CorrectionError(f"line {n}: a verified reference needs text and a speaker")
        lines.append((track, start, end, speaker, text))
    if verify and not lines:
        raise CorrectionError("an empty reference cannot be verified")
    lines.sort(key=lambda line: (line[1], line[0]))
    transcript = "".join(
        f"[{t} {format_time(s)}-{format_time(e)}] {text}\n" for t, s, e, _, text in lines
    )
    turns = "track\tstart\tend\tspeaker\n" + "".join(
        f"{t}\t{s / 1000:.3f}\t{e / 1000:.3f}\t{speaker}\n"
        for t, s, e, speaker, _ in lines
        if speaker
    )
    try:  # the scorer must be able to read what is written
        parse_transcript(transcript, sources)
        parse_turns(turns, sources)
    except GoldenError as exc:
        raise CorrectionError(str(exc)) from exc
    (sample_dir / TRANSCRIPT_FILE).write_text(transcript, encoding="utf-8")
    (sample_dir / TURNS_FILE).write_text(turns, encoding="utf-8")

    if body.get("language") in LANGUAGES:
        meta["language"] = body["language"]
    if isinstance(body.get("tags"), list):
        meta["tags"] = [t for t in TAGS if t in body["tags"]]
    if isinstance(body.get("speakers"), int) and body["speakers"] > 0:
        meta["speakers"] = body["speakers"]
    if isinstance(body.get("notes"), str):
        meta["notes"] = body["notes"].strip()
    at = now.isoformat(timespec="seconds")
    meta.setdefault("corrections", []).append(
        {
            "by": by,
            "machine_user": machine_user,
            "at": at,
            "action": "verified" if verify else "saved",
            "lines": len(lines),
            "words": sum(len(line[4].split()) for line in lines),
        }
    )
    if verify:
        meta["reference_status"] = "verified"
        meta["verified_by"], meta["verified_at"] = by, at
    else:
        meta["reference_status"] = "to_correct"
        meta.pop("verified_by", None)
        meta.pop("verified_at", None)
    write_meta(sample_dir, meta)
    return meta


class Handler(BaseHTTPRequestHandler):
    root: Path = GOLDEN_DIR
    conventions: Path = CONVENTIONS
    machine_user = "unknown"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - stdlib name
        pass  # no request log: URLs name samples, and the console stays readable

    def _local_only(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        if host not in LOCAL_HOSTS:
            self.send_error(HTTPStatus.FORBIDDEN, "open the page as http://127.0.0.1:<port>/")
            return False
        return True

    def _json(self, data: object, status: int = 200) -> None:
        payload = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802 - stdlib name
        if not self._local_only():
            return
        path = unquote(urlparse(self.path).path)
        try:
            if path == "/" or path.startswith("/sample/"):
                payload = PAGE.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Content-Security-Policy", CSP)
                self.end_headers()
                self.wfile.write(payload)
            elif path == "/api/samples":
                self._json(list_samples(self.root))
            elif path == "/api/coverage":
                self._json(coverage(self.root))
            elif path == "/api/conventions":
                self._json({"markdown": self.conventions.read_text(encoding="utf-8")})
            elif path.startswith("/api/samples/"):
                self._json(sample_detail(self.root, path.removeprefix("/api/samples/")))
            elif path.startswith("/audio/"):
                sample_id, _, name = path.removeprefix("/audio/").partition("/")
                self._audio(sample_id, name)
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
        except FileNotFoundError:
            self.send_error(HTTPStatus.NOT_FOUND)

    def _audio(self, sample_id: str, name: str) -> None:
        sample_dir = _sample_dir(self.root, sample_id)
        allowed = {t["audio"] for t in _meta(sample_dir)["tracks"]}
        if name not in allowed:
            raise FileNotFoundError(name)
        file = sample_dir / name
        size = file.stat().st_size
        start, end = 0, size - 1
        match = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        if match and (match.group(1) or match.group(2)):
            if match.group(1):
                start = int(match.group(1))
                end = int(match.group(2)) if match.group(2) else size - 1
            else:
                start = max(0, size - int(match.group(2)))
            end = min(end, size - 1)
            if start > end:
                self.send_error(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                return
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(file.name)[0] or "audio/mpeg")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        with file.open("rb") as f:
            f.seek(start)
            remaining = end - start + 1
            while remaining > 0 and (block := f.read(min(1 << 16, remaining))):
                self.wfile.write(block)
                remaining -= len(block)

    def do_POST(self) -> None:  # noqa: N802 - stdlib name
        if not self._local_only():
            return
        path = unquote(urlparse(self.path).path)
        verdict = re.match(r"^/api/samples/([A-Za-z0-9_-]+)/disagreements/([A-Za-z0-9_-]+)$", path)
        match = re.match(r"^/api/samples/([A-Za-z0-9_-]+)/reference$", path)
        if not (match or verdict):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if (self.headers.get("Content-Type") or "").split(";")[0] != "application/json":
            self.send_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        if verdict:
            self._judge(verdict.group(1), verdict.group(2), length)
            return
        assert match is not None
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            meta = save_reference(
                self.root, match.group(1), body, self.machine_user, datetime.now(UTC)
            )
            self._json({"meta": meta})
        except FileNotFoundError:
            self.send_error(HTTPStatus.NOT_FOUND)
        except (CorrectionError, json.JSONDecodeError, AttributeError) as exc:
            self._json({"error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)

    def _judge(self, sample_id: str, passage_id: str, length: int) -> None:
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            by = _clean_text(body.get("by"))
            if not by:
                raise CorrectionError("type your name first")
            passage = judge(
                _sample_dir(self.root, sample_id),
                passage_id,
                str(body.get("verdict")),
                f"{by} ({self.machine_user})",
                datetime.now(UTC),
            )
            self._json({"passage": passage})
        except (FileNotFoundError, KeyError):
            self.send_error(HTTPStatus.NOT_FOUND)
        except (CorrectionError, ValueError, AttributeError) as exc:
            self._json({"error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)


def serve(root: Path = GOLDEN_DIR, port: int = 8765) -> None:
    handler = type("BoundHandler", (Handler,), {"root": root, "machine_user": _machine_user()})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    print(f"correction page: http://127.0.0.1:{port}/   (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def _machine_user() -> str:
    try:
        return f"{getpass.getuser()}@{socket.gethostname()}"
    except OSError:
        return "unknown"

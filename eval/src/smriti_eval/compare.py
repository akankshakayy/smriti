"""Comparison page for the golden calls: `python -m smriti_eval compare` (make compare-page).

A small local server (127.0.0.1 only, like the correction page) with one page:
every Sahayak golden call with its audio and every draft transcript side by side
(Sarvam, Groq Whisper + local voices, the live Sahayak site, faster-whisper, the
on-prem candidates and any draft added later: drafts/*.json are read on every
request, so a new one shows up on reload). Per line: time and speaker label; per
system: words and lines. Clicking a line plays that moment.

COVERAGE, NOT ACCURACY: nothing here says which draft is right. Accuracy needs the
typed references (4.2). Nothing is written, nothing is sent anywhere: the page
loads no external resources (CSP), and the data stays in the git-ignored golden
folder (eval/golden), synced only with Eko's server (`make eval-sync`).
"""

from __future__ import annotations

import json
from http import HTTPStatus
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from smriti_eval.correct import CSP, Handler, _meta, _sample_dir
from smriti_eval.golden import GOLDEN_DIR, META_FILE
from smriti_eval.golden_import import DRAFTS_DIR

PAGE = Path(__file__).with_name("compare_page.html")
LABEL = "coverage, not accuracy"
SOURCE = "sahayak_call"
# Column order: the imported drafts first, then on-prem candidates by name.
KNOWN_ORDER = (
    "sarvam",
    "groq_whisper_local_voices",
    "sahayak_live",
    "faster_whisper_large-v3-turbo",
)


def _order(name: str) -> tuple[int, str]:
    return (KNOWN_ORDER.index(name), name) if name in KNOWN_ORDER else (len(KNOWN_ORDER), name)


def _words(lines: list[dict[str, Any]]) -> int:
    return sum(len(str(line.get("text", "")).split()) for line in lines)


def _drafts(sample_dir: Path) -> list[dict[str, Any]]:
    """Every draft of a sample: those listed in meta.json and any other
    drafts/*.json (a run that has not updated meta.json yet)."""
    meta = _meta(sample_dir)
    files = {entry["file"] for entry in meta.get("drafts", [])}
    folder = sample_dir / DRAFTS_DIR
    if folder.is_dir():
        files |= {f"{DRAFTS_DIR}/{p.name}" for p in folder.glob("*.json")}
    out = []
    for rel in files:
        path = sample_dir / rel
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue  # a draft being written right now
        lines = [
            {
                "track": str(line.get("track", "")),
                "start_ms": int(line.get("start_ms", 0)),
                "end_ms": int(line.get("end_ms", 0)),
                "speaker": str(line.get("speaker", "")),
                "text": str(line.get("text", "")),
            }
            for line in data.get("lines", [])
        ]
        lines.sort(key=lambda line: (line["start_ms"], line["end_ms"]))
        out.append(
            {
                "name": str(data.get("name", path.stem)),
                "provider": str(data.get("provider", "")),
                "model": str(data.get("model", "")),
                "on_prem": bool(data.get("on_prem", False)),
                "words": _words(lines),
                "speakers": sorted({line["speaker"] for line in lines if line["speaker"]}),
                "lines": lines,
            }
        )
    return sorted(out, key=lambda d: _order(d["name"]))


def list_calls(root: Path) -> dict[str, Any]:
    """The calls with their audio length and words per system, and every system name."""
    calls = []
    systems: set[str] = set()
    for path in sorted(p for p in root.iterdir() if (p / META_FILE).exists()):
        meta = _meta(path)
        if meta.get("source") != SOURCE:
            continue
        drafts = _drafts(path)
        systems |= {d["name"] for d in drafts}
        calls.append(
            {
                "id": meta.get("id", path.name),
                "title": meta.get("title", path.name),
                "language": meta.get("language"),
                "tags": meta.get("tags", []),
                "duration_s": (meta.get("origin") or {}).get("duration_s"),
                "words": {d["name"]: d["words"] for d in drafts},
            }
        )
    calls.sort(key=lambda c: (len(c["id"]), c["id"]))
    return {"label": LABEL, "systems": sorted(systems, key=_order), "calls": calls}


def call_detail(root: Path, call_id: str) -> dict[str, Any]:
    sample_dir = _sample_dir(root, call_id)
    meta = _meta(sample_dir)
    if meta.get("source") != SOURCE:
        raise FileNotFoundError(call_id)
    return {
        "label": LABEL,
        "id": meta.get("id", call_id),
        "title": meta.get("title", call_id),
        "language": meta.get("language"),
        "reference_status": meta.get("reference_status"),
        "tracks": [{"source": t["source"], "audio": t["audio"]} for t in meta["tracks"]],
        "drafts": _drafts(sample_dir),
    }


class CompareHandler(Handler):
    """Read-only: GET only (the correction page's POST is not offered here)."""

    def do_GET(self) -> None:  # noqa: N802 - stdlib name
        if not self._local_only():
            return
        path = unquote(urlparse(self.path).path)
        try:
            if path == "/" or path.startswith("/call/"):
                payload = PAGE.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Content-Security-Policy", CSP)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(payload)
            elif path == "/favicon.ico":
                self.send_response(HTTPStatus.NO_CONTENT)
                self.end_headers()
            elif path == "/api/calls":
                self._json(list_calls(self.root))
            elif path.startswith("/api/calls/"):
                self._json(call_detail(self.root, path.removeprefix("/api/calls/")))
            elif path.startswith("/audio/"):
                sample_id, _, name = path.removeprefix("/audio/").partition("/")
                self._audio(sample_id, name)
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
        except FileNotFoundError:
            self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802 - stdlib name
        self.send_error(HTTPStatus.METHOD_NOT_ALLOWED)


def serve(root: Path = GOLDEN_DIR, port: int = 8766) -> None:
    handler = type("BoundCompareHandler", (CompareHandler,), {"root": root})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    print(f"comparison page ({LABEL}): http://127.0.0.1:{port}/   (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()

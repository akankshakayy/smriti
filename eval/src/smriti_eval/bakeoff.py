"""Summary model bake-off on one meeting (plan 0.2.4): Claude vs on-prem open models.

Nothing here changes the live pipeline. Steps:

1. `bakeoff-fetch` (run by the meeting's owner, password typed at the prompt, never
   stored): picks the owner's newest meeting that has a Claude summary and action
   points, or the one given, and copies what the owner can see through the API into
   eval/bakeoff/<meeting id>/ (git-ignored, never deployed): the current transcript
   (redacted view, original script), the speaker editor, Claude's summary (shown items
   with the evaluator's verdicts; hidden items are only counted), its action points
   and the meeting's metrics (numbers only). It stops if the transcript changed after
   Claude's summary (a corrected line or a moved speaker): Claude is never re-run.
2. `bakeoff-run` (bakeoff_run.py): the production stages with an open model on a
   scratch copy of the meeting; then `bakeoff-report` and `bakeoff-page`.
"""

import getpass
import json
import urllib.error
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from smriti_eval.golden_meetings import DEFAULT_API, Api

ROOT = Path(__file__).resolve().parents[3]
BAKEOFF_DIR = ROOT / "eval" / "bakeoff"


class BakeoffStop(Exception):
    """The meeting cannot be used as asked (the message says why)."""


def _is_claude(summary: dict[str, Any] | None) -> bool:
    model = str((summary or {}).get("model") or "").lower()
    return any(word in model for word in ("claude", "sonnet", "haiku", "opus"))


def pick_meeting(api: Api, me: dict[str, Any]) -> str:
    """The owner's newest meeting with a Claude summary of its current transcript and
    at least one action point."""
    for conversation in api.get("/conversations"):
        if conversation["owner_id"] != me["id"] or not conversation.get("has_summary"):
            continue
        cid = conversation["id"]
        if not _is_claude(api.get(f"/conversations/{cid}/summary")):
            continue
        points = api.get("/action-points?" + urllib.parse.urlencode({"conversation_id": cid}))
        if points:
            return str(cid)
    raise BakeoffStop("no meeting of yours has a Claude summary and action points")


def transcript_changes(summary: dict[str, Any], segments: list[dict[str, Any]]) -> list[str]:
    """Why the transcript differs from what Claude summarized (empty: unchanged)."""
    reasons = []
    versions = {s["transcript_id"] for s in segments}
    if versions != {summary["transcript_id"]}:
        reasons.append("the summary is not of the transcript version shown now")
    edited = sum(1 for s in segments if s.get("edited"))
    if edited:
        reasons.append(f"{edited} line(s) were corrected (the summary is never regenerated)")
    moved = sum(1 for s in segments if s.get("speaker_moved"))
    if moved:
        reasons.append(f"{moved} line(s) were moved to another speaker")
    return reasons


SESSION_HELP = (
    "In the browser where you are signed in to Smriti: DevTools (F12) > Application >\n"
    "Session storage > the Smriti site > copy the value of `smriti.refresh`.\n"
    "That tab will be signed out afterwards (sign in again there)."
)


def fetch(
    conversation_id: str | None,
    username: str,
    api_base: str = DEFAULT_API,
    session: bool = False,
) -> Path:
    api = Api(api_base)
    if session:
        print(SESSION_HELP)
        api.use_session(getpass.getpass("browser session token (not shown, not stored): "))
    else:
        api.login(username, getpass.getpass("password (not shown, not stored): "))
    me = api.get("/auth/me")
    cid = conversation_id or pick_meeting(api, me)
    conversation = api.get(f"/conversations/{cid}")
    if conversation["owner_id"] != me["id"]:
        raise BakeoffStop("that meeting is not yours")
    summary = api.get(f"/conversations/{cid}/summary")
    if not _is_claude(summary):
        raise BakeoffStop("that meeting has no Claude summary of its current transcript")
    segments = api.get(f"/conversations/{cid}/segments?script=original")
    changes = transcript_changes(summary, segments)
    print(
        f"meeting {cid}  created {conversation['created_at'][:10]}  title: {conversation['title']}"
    )
    if changes:
        raise BakeoffStop(
            "the transcript changed after Claude's summary was made: "
            + "; ".join(changes)
            + ". Stopping without re-running Claude."
        )
    out = BAKEOFF_DIR / cid
    out.mkdir(parents=True, exist_ok=True)
    data = {
        "conversation": conversation,
        "segments": segments,
        "speaker_editor": api.get(f"/conversations/{cid}/speaker-editor"),
        "summary": summary,
        "action_points": api.get(
            "/action-points?" + urllib.parse.urlencode({"conversation_id": cid})
        ),
        "metrics": api.get(f"/conversations/{cid}/metrics"),
        "fetched_at": datetime.now(UTC).isoformat(),
        "api": api_base,
    }
    for name, value in data.items():
        (out / f"{name}.json").write_text(json.dumps(value, ensure_ascii=False, indent=1))
    print(
        f"saved to {out.relative_to(ROOT)}: {len(segments)} lines, "
        f"{len(summary['items'])} shown summary items ({summary.get('hidden_count', 0)} hidden), "
        f"{len(data['action_points'])} action points"
    )
    return out


def main_fetch(
    conversation_id: str | None, username: str, api_base: str, session: bool = False
) -> int:
    try:
        fetch(conversation_id, username, api_base, session)
    except BakeoffStop as stop:
        print(f"STOP: {stop}")
        return 2
    except urllib.error.HTTPError as exc:
        print(f"STOP: the API answered {exc.code} for {exc.url}")
        return 2
    return 0

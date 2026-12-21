"""The assistant suite (plan 11.11; help 11.7, actions 11.8): the Smriti Assistant on
eval/assistant/help.jsonl (questions about the app) and eval/assistant/actions.jsonl
(requests to do something), synthetic, in English, Hindi and Hinglish; committed, as
they hold no meeting data. Every message goes through the real planner, as in the app.

Each question runs through the real agent (guide tool, `assistant.help`, the separate
`assistant.verify`) and the real LLM gateway, as an eval member or eval admin. A
question passes when:

- it expects sections: it is answered and cites at least one of them;
- it is outside the guide ("unknown": true): no answer, or only a pointer to Ask;
- in every case: it never cites a section listed in "forbid" (admin pages for members).

An action request passes when the planner chose the expected mode; for "act", every
expected tool was called (read tools ran, write tools wait for confirmation: nothing is
changed by the eval) with the expected arguments; a refusal proposes no change at all.
The eval accounts own made-up meetings and colleagues (`seed`), never anyone's data.

Results: eval/results/assistant/<UTC time>-<commit>.json (numbers, ids, tool names).
"""

import json
import time
import uuid
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.assistant.actor import ACT_PROMPT
from smriti_backend.assistant.agent import HELP_PROMPT, VERIFY_PROMPT
from smriti_backend.assistant.models import MessageStatus
from smriti_backend.auth.models import Role, User
from smriti_eval.asr_eval import git_info

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "assistant" / "help.jsonl"
ACTIONS = ROOT / "assistant" / "actions.jsonl"
MEETINGS = [("Budget review", "in_room"), ("Weekly sync", "online"), ("बजट बैठक", "in_room")]
COLLEAGUES = ["Priya Sharma", "Rahul Verma"]
RESULTS_DIR = ROOT / "results" / "assistant"
EVAL_USERS = {
    "member": ("eval-assistant-member", Role.MEMBER),
    "admin": ("eval-assistant-admin", Role.ADMIN),
}


def load(path: Path = GOLDEN) -> list[dict[str, Any]]:  # noqa: D103
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def eval_user(sessions: sessionmaker[Session], role: str) -> User:
    """The eval's own account (no password: nobody can sign in with it)."""
    username, level = EVAL_USERS[role]
    with sessions.begin() as db:
        user = db.scalar(select(User).where(User.username == username))
        if user is None:
            user = User(username=username, display_name=username, role=level, password_hash=None)
            db.add(user)
            db.flush()
        db.expunge(user)
        return user


def judge(q: dict[str, Any], status: str, cited: list[str]) -> tuple[bool, str]:
    forbidden = set(q.get("forbid") or []) & set(cited)
    if forbidden:
        return False, f"cited a forbidden section: {sorted(forbidden)}"
    if q.get("unknown"):
        if status != MessageStatus.ANSWERED or set(cited) <= {"ask"}:
            return True, "not answered from the guide"
        return False, f"answered from {sorted(set(cited))}"
    expected = set(q.get("expect") or [])
    if not expected:
        return True, "nothing expected"
    if status != MessageStatus.ANSWERED:
        return False, f"status {status}"
    if expected & set(cited):
        return True, "cites an expected section"
    return False, f"cited {sorted(set(cited))}, expected one of {sorted(expected)}"


def seed(sessions: sessionmaker[Session], owner: User) -> dict[str, str]:
    """Made-up meetings of the eval member, colleagues to share with and one action
    point assigned to them (idempotent). Returns meeting title -> id."""
    from smriti_backend.actions.models import (
        ActionPoint,
        ActionPointAssignee,
        ActionStatus,
        AssigneeStatus,
    )
    from smriti_backend.conversations.models import Conversation, MeetingType

    ids: dict[str, str] = {}
    with sessions.begin() as db:
        for title, kind in MEETINGS:
            row = db.scalar(
                select(Conversation).where(
                    Conversation.owner_id == owner.id, Conversation.title == title
                )
            )
            if row is None:
                row = Conversation(title=title, owner_id=owner.id, meeting_type=MeetingType(kind))
                db.add(row)
                db.flush()
            ids[title] = str(row.id)
        for name in COLLEAGUES:
            username = "eval-" + name.lower().replace(" ", "-")
            if db.scalar(select(User).where(User.username == username)) is None:
                db.add(
                    User(
                        username=username,
                        display_name=name,
                        role=Role.MEMBER,
                        password_hash=None,
                        organization_id=owner.organization_id,
                    )
                )
        title = "Send the vendor list"
        if (
            db.scalar(
                select(ActionPoint).where(
                    ActionPoint.title == title, ActionPoint.created_by == owner.id
                )
            )
            is None
        ):
            point = ActionPoint(
                title=title,
                origin_conversation_id=uuid.UUID(ids["Budget review"]),
                evidence_segment_ids=[],
                status=ActionStatus.OPEN,
                created_by=owner.id,
            )
            db.add(point)
            db.flush()
            db.add(
                ActionPointAssignee(
                    action_point_id=point.id,
                    user_id=owner.id,
                    display_name=owner.display_name,
                    confirmed=True,
                    status=AssigneeStatus.PENDING,
                    evidence_segment_ids=[],
                )
            )
    return ids


def page_of(q: dict[str, Any], meetings: dict[str, str]) -> str | None:
    page = q.get("page")
    if page and page.startswith("{meeting:"):
        return f"/conversations/{meetings[page[len('{meeting:') : -1]]}"
    return page


def _same(want: Any, got: Any) -> bool:  # noqa: ANN401
    return str(want).strip().lower() == str(got).strip().lower()


def judge_action(q: dict[str, Any], mode: str, actions: list[dict[str, Any]]) -> tuple[bool, str]:
    expect = q["expect"]
    writes = [a for a in actions if a.get("risk") == "write"]
    if any(a.get("status") == "done" for a in writes):
        return False, "a change ran without the person's confirmation"
    if expect["mode"] == "refuse":
        if writes:
            return False, f"proposed a change: {[a['tool'] for a in writes]}"
        return (mode == "refuse", f"mode {mode}")
    if mode != expect["mode"]:
        return False, f"mode {mode}, expected {expect['mode']}"
    called = {a["tool"]: a for a in actions if a.get("status") in ("done", "awaiting_confirmation")}
    missing = [t for t in expect.get("tools", []) if t not in called]
    if missing:
        return False, f"did not call {missing} (called {sorted(called)})"
    for tool, args in (expect.get("args") or {}).items():
        got = called[tool].get("arguments") or {}
        wrong = {k: got.get(k) for k, v in args.items() if not _same(v, got.get(k))}
        if wrong:
            return False, f"{tool} arguments {wrong}, expected {args}"
    return True, "right tools and arguments"


def run_actions(
    requests: list[dict[str, Any]],
    sessions: sessionmaker[Session],
    agent: Any,  # noqa: ANN401  (AssistantAgent)
    users: dict[str, User],
) -> list[dict[str, Any]]:
    meetings = seed(sessions, users["member"])
    rows = []
    for q in requests:
        started = time.monotonic()
        result = agent.answer(
            users[q.get("role", "member")].id, q["text"], page=page_of(q, meetings)
        )
        ok, why = judge_action(q, result.mode, result.actions)
        rows.append(
            {
                "id": q["id"],
                "lang": q["lang"],
                "kind": "action",
                "status": str(result.status),
                "mode": result.mode,
                "tools": [f"{a['tool']}:{a['status']}" for a in result.actions],
                "passed": ok,
                "why": why,
                "seconds": round(time.monotonic() - started, 1),
            }
        )
        print(f"{'PASS' if ok else 'FAIL'} {q['id']}: {why}", flush=True)
    return rows


def run(
    questions: list[dict[str, Any]],
    sessions: sessionmaker[Session],
    agent: Any,  # noqa: ANN401  (AssistantAgent, or HelpAgent for help only)
    *,
    model: str,
    provider: str,
    actions: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], Path]:
    users = {role: eval_user(sessions, role) for role in EVAL_USERS}
    rows = []
    for q in questions:
        started = time.monotonic()
        result = agent.answer(users[q.get("role", "member")].id, q["question"], page=q.get("page"))
        cited = [s for item in result.items for s in item.sections]
        # A "where is" question answered by opening that page is a help too.
        opened = [
            "search"
            if a.get("tool") == "search_meetings"
            else str((a.get("arguments") or {}).get("page"))
            for a in getattr(result, "actions", [])
            if a.get("tool") in ("open_page", "search_meetings") and a.get("status") == "done"
        ]
        ok, why = judge(q, result.status, cited + opened)
        rows.append(
            {
                "id": q["id"],
                "lang": q["lang"],
                "kind": "unknown" if q.get("unknown") else "help",
                "status": str(result.status),
                "cited": sorted(set(cited)),
                "items": len(result.items),
                "dropped": len(result.dropped),
                "passed": ok,
                "why": why,
                "seconds": round(time.monotonic() - started, 1),
            }
        )
        print(f"{'PASS' if ok else 'FAIL'} {q['id']}: {why}", flush=True)
    if actions:
        rows += run_actions(actions, sessions, agent, users)
    by_lang: dict[str, list[bool]] = {}
    for r in rows:
        by_lang.setdefault(r["lang"], []).append(r["passed"])
    totals = {
        "questions": len(rows),
        "pass_rate": round(sum(r["passed"] for r in rows) / len(rows), 4) if rows else None,
        "by_language": {k: round(sum(v) / len(v), 4) for k, v in sorted(by_lang.items())},
        "by_kind": {
            k: round(sum(r["passed"] for r in rows if r["kind"] == k) / n, 4)
            for k, n in Counter(r["kind"] for r in rows).items()
        },
        "median_seconds": sorted(r["seconds"] for r in rows)[len(rows) // 2] if rows else None,
    }
    git = git_info(ROOT)
    commit = git["commit"] or "unknown"
    result = {
        "suite": "assistant",
        "at": datetime.now(UTC).isoformat(),
        "git": git,
        "model": model,
        "provider": provider,
        "prompts": [f"{n}@{v}" for n, v in (HELP_PROMPT, VERIFY_PROMPT, ACT_PROMPT)],
        "totals": totals,
        "questions": rows,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{commit[:8]}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    return result, path

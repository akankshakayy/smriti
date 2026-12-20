"""The assistant suite (plan 11.11, help part 11.7): the Smriti Assistant's help agent
on eval/assistant/help.jsonl (synthetic questions about the app, in English, Hindi and
Hinglish; committed, as they hold no meeting data).

Each question runs through the real agent (guide tool, `assistant.help`, the separate
`assistant.verify`) and the real LLM gateway, as an eval member or eval admin. A
question passes when:

- it expects sections: it is answered and cites at least one of them;
- it is outside the guide ("unknown": true): no answer, or only a pointer to Ask;
- in every case: it never cites a section listed in "forbid" (admin pages for members).

Results: eval/results/assistant/<UTC time>-<commit>.json (numbers and section ids).
"""

import json
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.assistant.agent import HELP_PROMPT, VERIFY_PROMPT, HelpAgent
from smriti_backend.assistant.models import MessageStatus
from smriti_backend.auth.models import Role, User
from smriti_eval.asr_eval import git_info

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "assistant" / "help.jsonl"
RESULTS_DIR = ROOT / "results" / "assistant"
EVAL_USERS = {
    "member": ("eval-assistant-member", Role.MEMBER),
    "admin": ("eval-assistant-admin", Role.ADMIN),
}


def load(path: Path = GOLDEN) -> list[dict[str, Any]]:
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


def run(
    questions: list[dict[str, Any]],
    sessions: sessionmaker[Session],
    agent: HelpAgent,
    *,
    model: str,
    provider: str,
) -> tuple[dict[str, Any], Path]:
    users = {role: eval_user(sessions, role) for role in EVAL_USERS}
    rows = []
    for q in questions:
        started = time.monotonic()
        result = agent.answer(users[q.get("role", "member")].id, q["question"], page=q.get("page"))
        cited = [s for item in result.items for s in item.sections]
        ok, why = judge(q, result.status, cited)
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
        "prompts": [f"{n}@{v}" for n, v in (HELP_PROMPT, VERIFY_PROMPT)],
        "totals": totals,
        "questions": rows,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{commit[:8]}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    return result, path

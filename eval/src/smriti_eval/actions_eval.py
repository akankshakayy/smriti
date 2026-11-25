"""The action points golden set (plan 10.9): extraction and follow-up.

    eval/golden/actions/meetings/<id>.json    expected action points of a meeting
    eval/golden/actions/followups/<id>.json   what a later meeting says about one

Extraction is scored by running the pipeline's own extraction (propose, then
verify; nothing stored) on each verified meeting, then matching predicted to
expected action points one to one. A pair matches when they cite a common segment
or their titles share at least half their words. From the pairs:

- precision: matched / predicted; recall: matched / expected (summed over meetings);
- assignee accuracy: matched pairs whose assignee sets agree (names, or speaker
  labels for "I will…", compared case- and script-insensitively);
- deadline accuracy: matched pairs whose deadline phrases agree (both none, or one
  contains the other once normalized).

Follow-up is scored by running the follow-up step on meeting B for the expected
action point of meeting A. The verified proposal (or "none") must equal
`expected_status`.

Results go to eval/results/actions/<UTC time>-<commit>.json.
"""

import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from smriti_backend.context.relevance import normalize
from smriti_eval.asr_eval import git_info
from smriti_eval.coverage import coverage
from smriti_eval.golden import GoldenError

ROOT = Path(__file__).resolve().parents[2] / "golden" / "actions"
RESULTS_DIR = Path(__file__).resolve().parents[2] / "results" / "actions"
FOLLOW_STATUSES = {"done", "in_progress", "blocked", "none"}


@dataclass(frozen=True)
class ExpectedPoint:
    key: str
    title: str
    assignees: list[str]
    deadline_phrase: str | None
    blocked_by: list[str]
    segment_ids: list[str]


@dataclass(frozen=True)
class GoldenMeeting:
    id: str
    conversation_id: str
    status: str
    points: list[ExpectedPoint]


@dataclass(frozen=True)
class FollowUpCase:
    id: str
    status: str
    meeting_a: str
    key: str
    meeting_b: str
    expected_status: str


@dataclass(frozen=True)
class PredictedPoint:
    title: str
    assignees: list[str]
    deadline_phrase: str | None
    segment_ids: list[str]


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GoldenError(f"{path.name}: unreadable: {exc}") from exc
    if data.get("reference_status") not in ("draft", "verified"):
        raise GoldenError(f"{path.name}: reference_status must be draft or verified")
    return data


def load_meetings(root: Path = ROOT) -> list[GoldenMeeting]:
    out = []
    for path in sorted((root / "meetings").glob("*.json")) if (root / "meetings").exists() else []:
        data = _read(path)
        for key in ("conversation_id", "action_points"):
            if key not in data:
                raise GoldenError(f"{path.name}: missing {key!r}")
        points = []
        for i, p in enumerate(data["action_points"]):
            if not p.get("title") or not p.get("segment_ids"):
                raise GoldenError(f"{path.name}: action point {i} needs a title and segment_ids")
            points.append(
                ExpectedPoint(
                    p.get("key") or f"a{i + 1}",
                    p["title"],
                    list(p.get("assignees") or []),
                    p.get("deadline_phrase"),
                    list(p.get("blocked_by") or []),
                    list(p["segment_ids"]),
                )
            )
        out.append(
            GoldenMeeting(
                data.get("id", path.stem), data["conversation_id"], data["reference_status"], points
            )
        )
    return out


def load_followups(root: Path = ROOT) -> list[FollowUpCase]:
    out = []
    for path in (
        sorted((root / "followups").glob("*.json")) if (root / "followups").exists() else []
    ):
        data = _read(path)
        for key in ("meeting_a", "action_point_key", "meeting_b", "expected_status"):
            if key not in data:
                raise GoldenError(f"{path.name}: missing {key!r}")
        if data["expected_status"] not in FOLLOW_STATUSES:
            raise GoldenError(
                f"{path.name}: expected_status must be one of {sorted(FOLLOW_STATUSES)}"
            )
        out.append(
            FollowUpCase(
                data.get("id", path.stem),
                data["reference_status"],
                data["meeting_a"],
                data["action_point_key"],
                data["meeting_b"],
                data["expected_status"],
            )
        )
    return out


# --- matching and scoring ---------------------------------------------------------------


def _words(text: str) -> set[str]:
    return set(normalize(text).keys)


def title_similarity(a: str, b: str) -> float:
    x, y = _words(a), _words(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def same_people(a: Sequence[str], b: Sequence[str]) -> bool:
    key = lambda name: " ".join(normalize(name).keys)  # noqa: E731
    return {key(n) for n in a} == {key(n) for n in b}


def same_deadline(a: str | None, b: str | None) -> bool:
    if not a and not b:
        return True
    if not a or not b:
        return False
    x, y = " ".join(normalize(a).keys), " ".join(normalize(b).keys)
    return x in y or y in x


def match(
    expected: Sequence[ExpectedPoint], predicted: Sequence[PredictedPoint]
) -> list[tuple[int, int]]:
    """One-to-one (expected index, predicted index) pairs, best first."""
    scored = []
    for i, e in enumerate(expected):
        for j, p in enumerate(predicted):
            overlap = bool(set(e.segment_ids) & set(p.segment_ids))
            similarity = title_similarity(e.title, p.title)
            if overlap or similarity >= 0.5:
                scored.append((overlap + similarity, i, j))
    pairs, used_e, used_p = [], set(), set()
    for _, i, j in sorted(scored, reverse=True):
        if i not in used_e and j not in used_p:
            pairs.append((i, j))
            used_e.add(i)
            used_p.add(j)
    return sorted(pairs)


@dataclass
class MeetingScore:
    expected: int
    predicted: int
    matched: int
    assignee_right: int
    deadline_right: int
    pairs: list[dict[str, Any]] = field(default_factory=list)


def score_meeting(
    expected: Sequence[ExpectedPoint], predicted: Sequence[PredictedPoint]
) -> MeetingScore:
    pairs = match(expected, predicted)
    s = MeetingScore(len(expected), len(predicted), len(pairs), 0, 0)
    for i, j in pairs:
        e, p = expected[i], predicted[j]
        a_ok, d_ok = (
            same_people(e.assignees, p.assignees),
            same_deadline(e.deadline_phrase, p.deadline_phrase),
        )
        s.assignee_right += a_ok
        s.deadline_right += d_ok
        s.pairs.append(
            {"expected": e.key, "predicted": p.title, "assignee_ok": a_ok, "deadline_ok": d_ok}
        )
    return s


def _ratio(a: int, b: int) -> float | None:
    return round(a / b, 4) if b else None


# --- the run ----------------------------------------------------------------------------

Extractor = Callable[[str], list[PredictedPoint]]
FollowUpper = Callable[[ExpectedPoint, str], str]


def run(
    meetings: Sequence[GoldenMeeting],
    followups: Sequence[FollowUpCase],
    extract: Extractor,
    follow: FollowUpper,
    *,
    config: dict[str, Any],
    results_dir: Path = RESULTS_DIR,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[dict[str, Any], Path]:
    started = now()
    per_meeting, totals = [], MeetingScore(0, 0, 0, 0, 0)
    by_id = {m.id: m for m in meetings}
    for m in meetings:
        s = score_meeting(m.points, extract(m.conversation_id))
        for name in ("expected", "predicted", "matched", "assignee_right", "deadline_right"):
            setattr(totals, name, getattr(totals, name) + getattr(s, name))
        per_meeting.append({"id": m.id, "reference_status": m.status, **s.__dict__})
    per_case = []
    for c in followups:
        meeting = by_id.get(c.meeting_a)
        point = next((p for p in meeting.points if p.key == c.key), None) if meeting else None
        if point is None:
            raise GoldenError(
                f"{c.id}: no action point {c.key!r} in golden meeting {c.meeting_a!r}"
            )
        got = follow(point, c.meeting_b)
        per_case.append(
            {
                "id": c.id,
                "reference_status": c.status,
                "expected": c.expected_status,
                "got": got,
                "correct": got == c.expected_status,
            }
        )
    result = {
        "suite": "actions",
        "golden_coverage": coverage(),
        "run_at": started.isoformat(),
        "git": git_info(Path(__file__).resolve().parent),
        "config": config,
        "totals": {
            "precision": _ratio(totals.matched, totals.predicted),
            "recall": _ratio(totals.matched, totals.expected),
            "assignee_accuracy": _ratio(totals.assignee_right, totals.matched),
            "deadline_accuracy": _ratio(totals.deadline_right, totals.matched),
            "follow_up_accuracy": _ratio(sum(c["correct"] for c in per_case), len(per_case)),
            "meetings": len(per_meeting),
            "follow_up_cases": len(per_case),
        },
        "meetings": per_meeting,
        "follow_ups": per_case,
    }
    results_dir.mkdir(parents=True, exist_ok=True)
    git = result["git"]
    commit = (git["commit"] or "nogit")[:8] + ("-dirty" if git["dirty"] else "")
    path = results_dir / f"{started.strftime('%Y%m%dT%H%M%SZ')}-{commit}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return result, path


def format_table(result: dict[str, Any]) -> str:
    def f(v: float | None) -> str:
        return "-" if v is None else f"{v:.2f}"

    rows = [["meeting", "status", "expected", "predicted", "matched", "assignee ok", "deadline ok"]]
    for m in result["meetings"]:
        rows.append(
            [
                m["id"],
                m["reference_status"],
                str(m["expected"]),
                str(m["predicted"]),
                str(m["matched"]),
                str(m["assignee_right"]),
                str(m["deadline_right"]),
            ]
        )
    t = result["totals"]
    rows.append(
        [
            "TOTAL",
            "",
            f"P {f(t['precision'])}",
            f"R {f(t['recall'])}",
            "",
            f(t["assignee_accuracy"]),
            f(t["deadline_accuracy"]),
        ]
    )
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    table = "\n".join("  ".join(v.ljust(w) for v, w in zip(r, widths, strict=True)) for r in rows)
    return (
        table
        + f"\nfollow-up accuracy: {f(t['follow_up_accuracy'])} over {t['follow_up_cases']} case(s)"
    )


# --- the pipeline as the runner uses it -------------------------------------------------


def pipeline_extractor(sessions: Any, gateway: Any, settings: Any) -> Extractor:  # noqa: ANN401
    from smriti_backend.actions.extraction import dry_run

    def extract(conversation_id: str) -> list[PredictedPoint]:
        kept, by_ref, _ = dry_run(uuid.UUID(conversation_id), sessions, gateway, settings)
        out = []
        for c in kept:
            people = [a.name or a.speaker or "" for a in c.assignees if a.name or a.speaker]
            segs = [by_ref[r].line.segment_id for r in c.refs]
            out.append(PredictedPoint(c.title, people, c.deadline[0] if c.deadline else None, segs))
        return out

    return extract


def pipeline_follow_upper(sessions: Any, gateway: Any, settings: Any) -> FollowUpper:  # noqa: ANN401
    from smriti_backend.actions.follow_up import Tracked, dry_follow_up

    def follow(point: ExpectedPoint, meeting_b: str) -> str:
        tracked = [Tracked("A1", uuid.uuid4(), point.title, point.assignees, point.deadline_phrase)]
        kept = [
            p
            for p in dry_follow_up(tracked, uuid.UUID(meeting_b), sessions, gateway, settings)
            if p.kind == "update"
        ]
        return kept[-1].status or "none" if kept else "none"

    return follow

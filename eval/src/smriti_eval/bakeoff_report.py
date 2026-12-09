"""Bake-off report and blind review page (plan 0.2.4).

    python -m smriti_eval bakeoff-report <meeting id>

Reads eval/bakeoff/<meeting id>/ (git-ignored): what `bakeoff-fetch` saved (Claude's
summary and action points as they are in production) and one `<model>.json` per open
model from `bakeoff-run`, plus `host-<model>.json` (load time and peak memory measured
on the R730). Writes, next to them:

- `report.json` and `report.md`: numbers only, never meeting text (safe to copy into
  reports/);
- `review.html`: the blind review page. The three summaries as A / B / C in a random
  order (fixed per meeting in `review-key.json`), employee-visible items only (what a
  person would see: evaluator-unsupported items hidden, as in production), every
  citation a link to its transcript line, a mark per item (correct / partly / wrong)
  kept in the browser (localStorage) and downloadable, and a Reveal button. It holds
  meeting text, so it stays on this machine (git-ignored) and is served only on
  127.0.0.1 (`make bakeoff-review MEETING=<id>`).

Overlap with Claude is information only (not a score): an item "overlaps" when its
words match a Claude item of the same kind at token-set similarity >= OVERLAP_MIN
(rapidfuzz, greedy one-to-one).
"""

import html
import json
import random
import secrets
from collections import Counter
from pathlib import Path
from typing import Any

from smriti_eval.bakeoff import BAKEOFF_DIR

OPEN_MODELS = ("gpt-oss-20b", "sarvam-30b")
OVERLAP_MIN = 70.0
KINDS = ("point", "decision", "commitment", "action_item")


def _load(path: Path) -> Any:  # noqa: ANN401 - JSON
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def claude_side(folder: Path) -> dict[str, Any]:
    """Claude's production summary and action points, as fetched (never re-run)."""
    summary = _load(folder / "summary.json") or {}
    points = _load(folder / "action_points.json") or []
    metrics = _load(folder / "metrics.json") or {}
    items = [
        {
            "kind": i["kind"],
            "text": i["text"],
            "owner": i.get("owner"),
            "due": i.get("due"),
            "citations": [str(c) for c in i.get("citations", [])],
            "verdict": i.get("verdict"),
        }
        for i in summary.get("items", [])
    ]
    return {
        "model": summary.get("model"),
        "prompt_version": summary.get("prompt_version"),
        "pass_rate": summary.get("pass_rate"),
        "hidden_count": summary.get("hidden_count", 0),
        "items": items,
        "action_points": [
            {
                "title": p["title"],
                "assignees": [
                    {"display_name": a["display_name"], "confirmed": a["confirmed"]}
                    for a in p.get("assignees", [])
                ],
                "deadline": (
                    None
                    if not p.get("deadline")
                    else {
                        "source": p["deadline"]["source"],
                        "stated_as": p["deadline"].get("stated_as"),
                    }
                ),
                "evidence_segment_ids": p.get("evidence_segment_ids", []),
            }
            for p in points
        ],
        "metrics": metrics,
    }


def open_side(run: dict[str, Any]) -> dict[str, Any]:
    summary = run.get("summary") or {}
    return {
        "model": summary.get("model"),
        "prompt_version": summary.get("prompt_version"),
        "pass_rate": summary.get("pass_rate"),
        "items": summary.get("items", []),
        "action_points": run.get("actions", {}).get("proposed_and_kept", []),
    }


def overlap(mine: list[dict[str, Any]], claude: list[dict[str, Any]]) -> dict[str, Any]:
    from rapidfuzz import fuzz

    pairs = sorted(
        (
            (fuzz.token_set_ratio(a["text"], b["text"]), i, j)
            for i, a in enumerate(mine)
            for j, b in enumerate(claude)
            if a["kind"] == b["kind"]
        ),
        reverse=True,
    )
    used_a: set[int] = set()
    used_b: set[int] = set()
    for score, i, j in pairs:
        if score < OVERLAP_MIN:
            break
        if i in used_a or j in used_b:
            continue
        used_a.add(i)
        used_b.add(j)
    return {
        "matched": len(used_a),
        "of_model_items": len(mine),
        "of_claude_items": len(claude),
        "method": f"rapidfuzz token_set_ratio >= {OVERLAP_MIN:g}, same kind, one-to-one",
    }


def _visible(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [i for i in items if i.get("verdict") != "unsupported"]


def model_numbers(
    run: dict[str, Any], segment_ids: set[str], claude_items: list[dict[str, Any]]
) -> dict[str, Any]:
    calls = run.get("calls", [])
    open_calls = [c for c in calls if c.get("valid_json") is not None]
    checks = [c for c in calls if c.get("valid_json") is None]
    items = (run.get("summary") or {}).get("items", [])
    cited = [c for i in items for c in i.get("citations", [])]
    dropped = run.get("summary_dropped", [])
    actions = run.get("actions", {})
    points = actions.get("proposed_and_kept", [])
    action_dropped = actions.get("dropped", [])

    def tokens(cs: list[dict[str, Any]], key: str) -> int:
        return sum(c.get(key) or 0 for c in cs)

    def by_purpose(cs: list[dict[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for c in cs:
            p = out.setdefault(
                c["purpose"],
                {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "seconds": 0.0,
                 "failed": 0},
            )  # fmt: skip
            p["calls"] += 1
            p["prompt_tokens"] += c.get("prompt_tokens") or 0
            p["completion_tokens"] += c.get("completion_tokens") or 0
            p["seconds"] += (c.get("latency_ms") or 0) / 1000
            p["failed"] += c.get("status") not in ("ok", "succeeded")
        return out

    return {
        "stages": [
            {k: s[k] for k in ("stage", "ok", "retries", "seconds")} for s in run.get("stages", [])
        ],
        "open_model_calls": by_purpose(open_calls),
        "check_calls": by_purpose(checks),
        "tokens": {
            "open_prompt": tokens(open_calls, "prompt_tokens"),
            "open_completion": tokens(open_calls, "completion_tokens"),
            "checks_prompt": tokens(checks, "prompt_tokens"),
            "checks_completion": tokens(checks, "completion_tokens"),
        },
        "valid_json": {
            "valid": sum(1 for c in open_calls if c["valid_json"]),
            "calls": len(open_calls),
            "rate": (
                round(sum(1 for c in open_calls if c["valid_json"]) / len(open_calls), 3)
                if open_calls
                else None
            ),
        },
        "items": dict(Counter(i["kind"] for i in items)),
        "verdicts": dict(Counter(i.get("verdict") or "none" for i in items)),
        "pass_rate": (run.get("summary") or {}).get("pass_rate"),
        "shown_items": len(_visible(items)),
        "citations": {
            "kept": len(cited),
            "kept_valid": sum(1 for c in cited if c in segment_ids),
            "dropped_items_by_reason": dict(Counter(d.get("reason", "?") for d in dropped)),
        },
        "owners_found": sum(1 for i in items if i.get("owner")),
        "dues_found": sum(1 for i in items if i.get("due")),
        "action_points": {
            "kept": len(points),
            "dropped_by_reason": dict(Counter(d.get("reason", "?") for d in action_dropped)),
            "with_confirmed_assignee": sum(
                1 for p in points if any(a.get("confirmed") for a in p.get("assignees", []))
            ),
            "with_any_assignee": sum(1 for p in points if p.get("assignees")),
            "stated_deadlines": sum(
                1 for p in points if (p.get("deadline") or {}).get("source") == "stated"
            ),
        },
        "overlap_with_claude_shown_items": overlap(_visible(items), claude_items),
    }


def claude_numbers(claude: dict[str, Any], segment_ids: set[str]) -> dict[str, Any]:
    items = claude["items"]
    cited = [c for i in items for c in i["citations"]]
    points = claude["action_points"]
    return {
        "note": "production summary reused as is (not regenerated); hidden items: count only",
        "items_shown": dict(Counter(i["kind"] for i in items)),
        "hidden_unsupported": claude["hidden_count"],
        "verdicts_shown": dict(Counter(i.get("verdict") or "none" for i in items)),
        "pass_rate": claude["pass_rate"],
        "citations": {"kept": len(cited), "kept_valid": sum(1 for c in cited if c in segment_ids)},
        "owners_found": sum(1 for i in items if i.get("owner")),
        "dues_found": sum(1 for i in items if i.get("due")),
        "action_points": {
            "kept": len(points),
            "with_confirmed_assignee": sum(
                1 for p in points if any(a["confirmed"] for a in p["assignees"])
            ),
            "with_any_assignee": sum(1 for p in points if p["assignees"]),
            "stated_deadlines": sum(
                1 for p in points if (p.get("deadline") or {}).get("source") == "stated"
            ),
        },
    }


def build(meeting: str, folder: Path | None = None) -> dict[str, Any]:
    folder = folder or BAKEOFF_DIR / meeting
    segments = _load(folder / "segments.json") or []
    segment_ids = {str(s["id"]) for s in segments}
    claude = claude_side(folder)
    report: dict[str, Any] = {
        "meeting": {
            "lines": len(segments),
            "speech_minutes": round((max((s["end_ms"] for s in segments), default=0)) / 60000, 1),
        },
        "claude": claude_numbers(claude, segment_ids),
        "models": {},
    }
    sides = {"claude": claude}
    for model in OPEN_MODELS:
        run = _load(folder / f"{model}.json")
        if run is None:
            report["models"][model] = {"status": "not run"}
            continue
        numbers = model_numbers(run, segment_ids, _visible(claude["items"]))
        numbers["host"] = _load(folder / f"host-{model}.json")
        report["models"][model] = numbers
        sides[model] = open_side(run)
    (folder / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    (folder / "report.md").write_text(markdown(report), encoding="utf-8")
    write_review(folder, segments, sides)
    return report


def markdown(report: dict[str, Any]) -> str:
    """Numbers only."""
    lines = [
        f"Meeting: {report['meeting']['lines']} lines, {report['meeting']['speech_minutes']} min.",
        "",
        "| | Claude (production) | " + " | ".join(report["models"]) + " |",
        "|---|---|" + "---|" * len(report["models"]),
    ]
    c = report["claude"]
    ms = report["models"]

    def cell(m: dict[str, Any], f: Any) -> str:  # noqa: ANN401
        if m.get("status"):
            return m["status"]
        try:
            return str(f(m))
        except (KeyError, TypeError):
            return "–"

    def seconds(m: dict[str, Any], stage: str) -> str:
        for s in m["stages"]:
            if s["stage"] == stage:
                ok = "" if s["ok"] else " FAILED"
                return f"{s['seconds']:.0f} s, {s['retries']} retries{ok}"
        return "–"

    rows: list[tuple[str, str, Any]] = [
        ("summarize", "(not re-run)", lambda m: seconds(m, "summarize")),
        ("evaluate (haiku)", "(not re-run)", lambda m: seconds(m, "evaluate_summary")),
        ("extract actions + verify", "(not re-run)", lambda m: seconds(m, "extract_actions")),
        ("open-model tokens in / out", "–",
         lambda m: f"{m['tokens']['open_prompt']} / {m['tokens']['open_completion']}"),
        ("valid JSON", "–",
         lambda m: f"{m['valid_json']['valid']}/{m['valid_json']['calls']}"),
        ("items (all)", "–", lambda m: sum(m["items"].values())),
        ("items shown (not unsupported)", sum(c["items_shown"].values()),
         lambda m: m["shown_items"]),
        ("unsupported (hidden)", c["hidden_unsupported"],
         lambda m: m["verdicts"].get("unsupported", 0)),
        ("partial", c["verdicts_shown"].get("partial", 0),
         lambda m: m["verdicts"].get("partial", 0)),
        ("pass rate", c["pass_rate"], lambda m: m["pass_rate"]),
        ("citations valid", f"{c['citations']['kept_valid']}/{c['citations']['kept']}",
         lambda m: f"{m['citations']['kept_valid']}/{m['citations']['kept']}"),
        ("items dropped by code", "–",
         lambda m: sum(m["citations"]["dropped_items_by_reason"].values())),
        ("owners / dues in summary", f"{c['owners_found']} / {c['dues_found']}",
         lambda m: f"{m['owners_found']} / {m['dues_found']}"),
        ("action points kept", c["action_points"]["kept"],
         lambda m: m["action_points"]["kept"]),
        ("action points dropped", "–",
         lambda m: sum(m["action_points"]["dropped_by_reason"].values())),
        ("with confirmed assignee", c["action_points"]["with_confirmed_assignee"],
         lambda m: m["action_points"]["with_confirmed_assignee"]),
        ("stated deadlines", c["action_points"]["stated_deadlines"],
         lambda m: m["action_points"]["stated_deadlines"]),
        ("overlap with Claude (info)", "–",
         lambda m: f"{m['overlap_with_claude_shown_items']['matched']} of "
                   f"{m['overlap_with_claude_shown_items']['of_model_items']}"),
        ("load time", "–", lambda m: f"{m['host']['load_seconds']:.0f} s"),
        ("peak memory", "–", lambda m: f"{m['host']['peak_rss_mb'] / 1024:.1f} GB"),
    ]  # fmt: skip
    for label, claude_value, f in rows:
        lines.append(
            f"| {label} | {claude_value} | " + " | ".join(cell(m, f) for m in ms.values()) + " |"
        )
    return "\n".join(lines) + "\n"


def write_review(folder: Path, segments: list[dict[str, Any]], sides: dict[str, Any]) -> Path:
    key_path = folder / "review-key.json"
    key = _load(key_path)
    names = sorted(sides)
    if not key or sorted(key.values()) != names:
        order = names[:]
        random.Random(secrets.randbits(64)).shuffle(order)
        key = {letter: name for letter, name in zip("ABC", order, strict=False)}
        key_path.write_text(json.dumps(key), encoding="utf-8")
    columns = {letter: _visible(sides[name]["items"]) for letter, name in key.items()}
    actions = {letter: sides[name]["action_points"] for letter, name in key.items()}
    data = {
        "segments": [
            {
                "id": str(s["id"]),
                "t": s["start_ms"] // 1000,
                "speaker": s.get("speaker_name") or s.get("speaker_label") or "",
                "text": s["text"],
                "unclear": bool(s.get("unclear")),
            }
            for s in segments
        ],
        "columns": columns,
        "actions": actions,
        "key": key,
    }
    page = REVIEW_HTML.replace(
        "__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    ).replace("__TITLE__", html.escape(f"Bake-off review {folder.name[:8]}"))
    out = folder / "review.html"
    out.write_text(page, encoding="utf-8")
    return out


def main(meeting: str) -> int:
    report = build(meeting)
    folder = BAKEOFF_DIR / meeting
    print((folder / "report.md").read_text(encoding="utf-8"))
    print(f"review page: {folder / 'review.html'}  (make bakeoff-review MEETING={meeting})")
    return 0 if report else 1


# The page itself (plain HTML + JS, no outside requests); __DATA__ is the JSON above.
REVIEW_HTML = (Path(__file__).parent / "bakeoff_review.html").read_text(encoding="utf-8")

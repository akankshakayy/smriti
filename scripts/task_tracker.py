"""Task tracker for the "Meeting Summary" project (docs/Task_Tracker.xlsx).

    python scripts/task_tracker.py generate   # make tracker: rebuild rows from the plan sheet
    python scripts/task_tracker.py check      # make tracker-check: validate against the manual

The plan (docs/Smriti_Project_Plan.xlsx, Plan tab) is the source of truth for task IDs,
status, dates, dependencies and the people needed. docs/task_tracker_text.toml adds plain
task names, Friday Win wording and notes. `generate` keeps Reviewer and Review Result
exactly as they were (and review comments written after "Review:" in Notes).

The rules come from docs/Task_Tracker_User_Manual.docx.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment
from openpyxl.worksheet.datavalidation import DataValidation

ROOT = Path(__file__).resolve().parent.parent
PLAN = ROOT / "docs" / "Smriti_Project_Plan.xlsx"
TRACKER = ROOT / "docs" / "Task_Tracker.xlsx"
TEXT = ROOT / "docs" / "task_tracker_text.toml"

PROJECT = "Meeting Summary"
OWNER_DEFAULT = "Akanksha"
COLUMNS = [
    "Task ID",
    "Project Name",
    "Task / Subtask",
    "Owner",
    "Priority",
    "Status",
    "Start Date",
    "Due Date",
    "Dependency / Blocker",
    "Friday Win / Milestone",
    "Notes",
    "Reviewer",
    "Review Result",
]
PRIORITIES = {"P0", "P1", "P2", "P3"}
STATUSES = {"Done", "In Progress", "To Be Started"}
REVIEW_RESULTS = {"", "Approved", "Disapproved"}
GENERIC_REVIEWERS = {"team", "manager", "pending", "tbd", "reviewer", "lead", "none", ""}
VAGUE_BLOCKERS = {"blocked", "pending", "waiting", "tbd", "n/a", ""}
# Plan status -> tracker status. "Blocked" / "Waiting on others" have started but wait on
# someone: the Dependency / Blocker column names who.
PLAN_STATUS = {
    "Done": "Done",
    "In progress": "In Progress",
    "Not started": "To Be Started",
    "Blocked": "In Progress",
    "Waiting on others": "In Progress",
}
# Roles in the plan's "Needs (others)" column that are not a person's name.
ROLE_ALIASES = {"Windows test machine": "IT"}
REVIEW_MARK = "Review:"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FRIDAY_RE = re.compile(r"^Fri (\d{4}-\d{2}-\d{2}): \S")
BLOCKER_RE = re.compile(r"^(None|\S.*? — \S.*)$")


@dataclass
class PlanRow:
    id: str
    phase: int
    level: int
    name: str
    details: str
    owner: str
    needs: str
    start: date | None
    due: date | None
    status: str  # plan wording
    completed: date | None
    depends: list[str]
    blocker: str
    notes: str


@dataclass
class Row:
    values: dict[str, str] = field(default_factory=dict)


def _date(v: object) -> date | None:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return None


def _s(v: object) -> str:
    return "" if v is None else str(v).strip()


def read_plan(path: Path | None = None) -> list[PlanRow]:
    ws = openpyxl.load_workbook(path or PLAN)["Plan"]
    header = [_s(c.value) for c in ws[1]]
    col = {name: i for i, name in enumerate(header)}
    rows: list[PlanRow] = []
    for r in ws.iter_rows(min_row=2, values_only=True):
        if r[0] is None:
            continue
        rows.append(
            PlanRow(
                id=_s(r[col["ID"]]),
                phase=int(r[col["Phase"]]),
                level=int(r[col["Level"]]),
                name=_s(r[col["Phase / task"]]),
                details=_s(r[col["Details"]]),
                owner=_s(r[col["Owner"]]) or OWNER_DEFAULT,
                needs=_s(r[col["Needs (others)"]]),
                start=_date(r[col["Start"]]),
                due=_date(r[col["Due"]]),
                status=_s(r[col["Status"]]),
                completed=_date(r[col["Completed on"]]),
                depends=[d.strip() for d in _s(r[col["Depends on"]]).split(";") if d.strip()],
                blocker=_s(r[col["Blocker"]]),
                notes=_s(r[col["Notes"]]),
            )
        )
    return rows


def friday_on_or_after(d: date) -> date:
    return d + timedelta(days=(4 - d.weekday()) % 7)


def fmt(d: date | None) -> str:
    return d.isoformat() if d else ""


def _p0(task_id: str, p0: list[str], phase: int) -> bool:
    return any(task_id == p or (p == str(phase) and "." not in p) for p in p0)


def _needs_text(needs: str, reason: str) -> str:
    roles = [ROLE_ALIASES.get(n.strip(), n.strip()) for n in needs.split(";") if n.strip()]
    roles = list(dict.fromkeys(roles))
    return f"Name needed ({', '.join(roles)}) — {reason or 'input needed for this task'}"


def build_rows(
    plan: list[PlanRow], text: dict, today: date, existing: dict[str, dict[str, str]]
) -> list[dict[str, str]]:
    tasks = text.get("tasks", {})
    phases = text.get("phases", {})
    p0 = [str(p) for p in text.get("p0", [])]
    by_id = {p.id: p for p in plan}
    missing = [p.id for p in plan if p.level > 0 and p.id not in tasks]
    if missing:
        raise SystemExit(f"docs/task_tracker_text.toml has no [tasks] entry for: {missing}")

    def status_of(p: PlanRow) -> str:
        if p.level == 0:
            kids = [k for k in plan if k.phase == p.phase and k.level > 0]
            ss = {PLAN_STATUS.get(k.status, k.status) for k in kids}
            if ss == {"Done"}:
                return "Done"
            if ss == {"To Be Started"}:
                return "To Be Started"
            return "In Progress"
        if p.status not in PLAN_STATUS:
            raise SystemExit(f"Plan row {p.id}: unknown status {p.status!r}")
        return PLAN_STATUS[p.status]

    def name_of(p: PlanRow) -> str:
        if p.level == 0:
            return phases[str(p.phase)]["name"]
        return tasks[p.id]["name"]

    out: list[dict[str, str]] = []
    for p in plan:
        status = status_of(p)
        t = tasks.get(p.id, {}) if p.level else {}
        kids = [k for k in plan if k.phase == p.phase and k.level > 0] if p.level == 0 else []

        if p.level == 0:
            starts = [k.start for k in kids if k.start]
            start = min(starts) if starts else None
            if status == "Done":
                due = max(k.completed for k in kids if k.completed)
            else:
                dues = [k.due for k in kids if k.due]
                due = max(dues) if dues else None
        else:
            start, due = p.start, p.due
            if status == "Done":
                due = p.completed or p.due
                if start and due and start > due:
                    start = due
        planned_due = due
        if status == "To Be Started" and due and due < today:
            due = None  # a planned date already passed: not a confident due date

        if status == "Done":
            blocker = "None"
        elif t.get("blocker") or p.blocker:
            blocker = t.get("blocker") or p.blocker
        else:
            parts = []
            if p.needs:
                parts.append(_needs_text(p.needs, t.get("needs", "")))
            for d in p.depends:
                dep = by_id.get(d)
                if dep and PLAN_STATUS.get(dep.status) != "Done":
                    parts.append(f"{dep.owner} — waits for {d} ({name_of(dep)})")
            blocker = "; ".join(parts) or "None"

        outcome = t.get("outcome") or phases[str(p.phase)]["outcome"]
        when = planned_due or start
        friday = f"Fri {fmt(friday_on_or_after(when))}: {outcome}" if when else ""

        if p.level == 0:
            done = sum(1 for k in kids if PLAN_STATUS.get(k.status) == "Done")
            notes = f"{done} of {len(kids)} tasks done"
        else:
            notes = "; ".join(x for x in [t.get("notes", ""), p.notes] if x)
            if not notes and p.details:
                notes = f"Deliverable: {p.details}"
        task_id = f"P{p.phase}" if p.level == 0 else p.id
        prev = existing.get(task_id, {})
        prev_notes = prev.get("Notes", "")
        if REVIEW_MARK in prev_notes:
            review = prev_notes[prev_notes.index(REVIEW_MARK) :]
            notes = f"{notes} | {review}" if notes else review

        out.append(
            {
                "Task ID": task_id,
                "Project Name": PROJECT,
                "Task / Subtask": name_of(p),
                "Owner": p.owner,
                "Priority": "P0" if _p0(p.id, p0, p.phase) else "P2",
                "Status": status,
                "Start Date": fmt(start),
                "Due Date": fmt(due),
                "Dependency / Blocker": blocker,
                "Friday Win / Milestone": friday,
                "Notes": notes,
                "Reviewer": prev.get("Reviewer", "") or "N/A",
                "Review Result": prev.get("Review Result", ""),
            }
        )
    return out


def read_tracker(path: Path | None = None) -> tuple[list[str], list[dict[str, str]]]:
    ws = openpyxl.load_workbook(path or TRACKER).worksheets[0]
    header = [_s(c.value) for c in ws[1]]
    rows = []
    for r in ws.iter_rows(min_row=2, values_only=True):
        if not any(v is not None and _s(v) for v in r):
            continue
        rows.append({h: _s(v) for h, v in zip(header, r, strict=False)})
    return header, rows


def write_tracker(rows: list[dict[str, str]], path: Path | None = None) -> None:
    path = path or TRACKER
    wb = openpyxl.load_workbook(path)
    ws = wb.worksheets[0]
    header = [_s(c.value) for c in ws[1]]
    if header[: len(COLUMNS)] != COLUMNS:
        raise SystemExit(f"{path.name}: columns changed; expected {COLUMNS}")
    if ws.max_row > 1:
        ws.delete_rows(2, ws.max_row - 1)
    wrap = Alignment(wrap_text=True, vertical="top")
    for i, row in enumerate(rows, start=2):
        for j, name in enumerate(COLUMNS, start=1):
            cell = ws.cell(i, j, row[name] or None)
            cell.number_format = "@"
            cell.alignment = wrap
    widths = [9, 17, 48, 12, 9, 14, 12, 12, 44, 46, 50, 14, 14]
    for j, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(j)].width = w
    ws.freeze_panes = "D2"
    last = max(len(rows) + 1, 2)
    ws.auto_filter.ref = f"A1:M{last}"
    ws.data_validations.dataValidation = []
    lists = (
        ("E", "P0,P1,P2,P3"),
        ("F", "Done,In Progress,To Be Started"),
        ("M", "Approved,Disapproved"),
    )
    for col, values in lists:
        dv = DataValidation(type="list", formula1=f'"{values}"', allow_blank=True)
        dv.add(f"{col}2:{col}{last}")
        ws.add_data_validation(dv)
    wb.save(path)


def check_rows(
    header: list[str], rows: list[dict[str, str]], plan_ids: set[str] | None, today: date
) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    if header != COLUMNS:
        errors.append(f"columns must be exactly {COLUMNS} (got {header})")
        return errors, warnings
    seen: set[str] = set()
    for n, r in enumerate(rows, start=2):
        tid = r["Task ID"]
        where = f"row {n} ({tid or 'no ID'})"

        def err(msg: str, where: str = where) -> None:
            errors.append(f"{where}: {msg}")

        if not tid:
            err("Task ID is empty")
        elif tid in seen:
            err("Task ID appears twice")
        seen.add(tid)
        if r["Project Name"] != PROJECT:
            err(f"Project Name must be exactly {PROJECT!r} (got {r['Project Name']!r})")
        if not r["Task / Subtask"]:
            err("Task / Subtask is empty")
        if not r["Owner"]:
            err("Owner is empty")
        if r["Priority"] not in PRIORITIES:
            err(f"Priority must be one of P0-P3 (got {r['Priority']!r})")
        status = r["Status"]
        if status not in STATUSES:
            err(f"Status must be Done, In Progress or To Be Started (got {status!r})")
        start, due = r["Start Date"], r["Due Date"]
        if not start:
            err("Start Date is required for every status")
        for label, v in (("Start Date", start), ("Due Date", due)):
            if v and not DATE_RE.match(v):
                err(f"{label} must be YYYY-MM-DD (got {v!r})")
            elif v:
                try:
                    date.fromisoformat(v)
                except ValueError:
                    err(f"{label} is not a real date ({v!r})")
        if status in ("In Progress", "Done") and not due:
            err(f"Due Date is required when Status is {status}")
        if start and due and DATE_RE.match(start) and DATE_RE.match(due) and due < start:
            err("Due Date is before Start Date")
        if status == "Done" and due and DATE_RE.match(due) and due > today.isoformat():
            err("a Done task cannot end in the future")
        blocker = r["Dependency / Blocker"]
        if blocker.strip().lower() in VAGUE_BLOCKERS:
            err("Dependency / Blocker must name a person and what is awaited, or be None")
        else:
            for part in blocker.split("; "):
                if not BLOCKER_RE.match(part):
                    err(f"Dependency / Blocker part {part!r} must be 'Name — explanation' or None")
        friday = r["Friday Win / Milestone"]
        m = FRIDAY_RE.match(friday)
        if not friday:
            err("Friday Win / Milestone is empty")
        elif not m:
            err("Friday Win / Milestone must read 'Fri YYYY-MM-DD: outcome'")
        else:
            try:
                fri = date.fromisoformat(m.group(1))
                if fri.weekday() != 4:
                    err(f"Friday Win date {fri} is not a Friday")
                elif due and DATE_RE.match(due) and fri < date.fromisoformat(due):
                    err("Friday Win date is before the Due Date")
            except ValueError:
                err("Friday Win date is not a real date")
        reviewer = r["Reviewer"]
        if reviewer.strip().lower() in GENERIC_REVIEWERS:
            err("Reviewer must be a person's name, or N/A (not Team, Manager, Pending or blank)")
        result = r["Review Result"]
        if result not in REVIEW_RESULTS:
            err(f"Review Result must be Approved, Disapproved or blank (got {result!r})")
        if result and reviewer == "N/A":
            err("a Review Result needs a named Reviewer")
        if result == "Disapproved" and REVIEW_MARK not in r["Notes"]:
            err(f"Disapproved needs the reviewer's comments in Notes after '{REVIEW_MARK}'")
        # Stale plan dates: allowed by the manual, but worth re-planning.
        if status == "In Progress" and due and DATE_RE.match(due) and due < today.isoformat():
            warnings.append(f"{where}: In Progress but expected completion {due} has passed")
        late_start = start and DATE_RE.match(start) and start < today.isoformat()
        if status == "To Be Started" and late_start:
            warnings.append(f"{where}: To Be Started but planned start {start} has passed")
    if plan_ids is not None:
        missing = sorted(plan_ids - seen)
        extra = sorted(seen - plan_ids)
        if missing:
            errors.append(f"plan tasks missing from the tracker: {missing}")
        if extra:
            errors.append(f"tracker rows not in the plan: {extra}")
    return errors, warnings


def plan_ids_of(plan: list[PlanRow]) -> set[str]:
    return {f"P{p.phase}" if p.level == 0 else p.id for p in plan}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("command", choices=["generate", "check"])
    ap.add_argument("--today", type=date.fromisoformat, default=date.today())
    ap.add_argument("--quiet", action="store_true", help="don't list warnings")
    args = ap.parse_args(argv)
    plan = read_plan()
    if args.command == "generate":
        _, old = read_tracker()
        existing = {r["Task ID"]: r for r in old}
        text = tomllib.loads(TEXT.read_text(encoding="utf-8"))
        rows = build_rows(plan, text, args.today, existing)
        write_tracker(rows)
        print(f"{TRACKER.relative_to(ROOT)}: {len(rows)} rows from {PLAN.relative_to(ROOT)}")
        return 0
    header, rows = read_tracker()
    errors, warnings = check_rows(header, rows, plan_ids_of(plan), args.today)
    if warnings and not args.quiet:
        print(f"{len(warnings)} warning(s) (dates to re-plan in the plan sheet):")
        for w in warnings:
            print(f"  warning: {w}")
    for e in errors:
        print(f"  ERROR: {e}")
    if errors:
        print(f"tracker-check FAILED: {len(errors)} error(s) in {len(rows)} rows")
        return 1
    print(f"tracker-check passed: {len(rows)} rows, {len(warnings)} warning(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

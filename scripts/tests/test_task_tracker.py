from datetime import date, datetime
from pathlib import Path

import openpyxl
import pytest

import task_tracker as tt
from task_tracker import COLUMNS, PlanRow, build_rows, check_rows

TODAY = date(2026, 11, 25)
TEXT = {
    "p0": ["2.1"],
    "phases": {
        "1": {"name": "Phase 1: First things", "outcome": "First outcome"},
        "2": {"name": "Phase 2: Second things", "outcome": "Second outcome"},
    },
    "tasks": {
        "1.1": {"name": "Do the first thing", "notes": "reports/x.md"},
        "1.2": {"name": "Do the second thing", "needs": "approve the notice"},
        "2.1": {"name": "New requirement thing", "outcome": "Special outcome"},
    },
}


def plan_row(id_: str, phase: int, level: int, status: str, **kw: object) -> PlanRow:
    base = dict(
        id=id_,
        phase=phase,
        level=level,
        name=id_,
        details="",
        owner="Akanksha",
        needs="",
        start=None,
        due=None,
        status=status,
        completed=None,
        depends=[],
        blocker="",
        notes="",
    )
    base.update(kw)
    return PlanRow(**base)  # type: ignore[arg-type]


def plan() -> list[PlanRow]:
    return [
        plan_row("1", 1, 0, ""),
        plan_row(
            "1.1",
            1,
            1,
            "Done",
            start=date(2026, 11, 20),
            due=date(2026, 11, 18),
            completed=date(2026, 11, 19),
        ),
        plan_row(
            "1.2",
            1,
            1,
            "Not started",
            needs="Compliance; Legal",
            start=date(2026, 11, 30),
            due=date(2026, 12, 2),
            depends=["2.1"],
        ),
        plan_row("2", 2, 0, ""),
        plan_row(
            "2.1",
            2,
            1,
            "In progress",
            start=date(2026, 11, 23),
            due=date(2026, 11, 26),
            details="A page",
        ),
    ]


def rows(existing: dict | None = None) -> list[dict[str, str]]:
    return build_rows(plan(), TEXT, TODAY, existing or {})


def by_id(rs: list[dict[str, str]]) -> dict[str, dict[str, str]]:
    return {r["Task ID"]: r for r in rs}


def test_generated_rows_follow_the_manual() -> None:
    rs = by_id(rows())
    assert list(rs) == ["P1", "1.1", "1.2", "P2", "2.1"]
    done = rs["1.1"]
    dates = (done["Status"], done["Start Date"], done["Due Date"])
    assert dates == ("Done", "2026-11-19", "2026-11-19")
    assert done["Friday Win / Milestone"] == "Fri 2026-11-20: First outcome"
    assert done["Dependency / Blocker"] == "None"
    assert done["Project Name"] == "Meeting Summary"
    todo = rs["1.2"]
    assert todo["Status"] == "To Be Started" and todo["Due Date"] == "2026-12-02"
    assert todo["Dependency / Blocker"] == (
        "Name needed (Compliance, Legal) — approve the notice; "
        "Akanksha — waits for 2.1 (New requirement thing)"
    )
    assert rs["2.1"]["Priority"] == "P0" and rs["1.1"]["Priority"] == "P2"
    assert rs["2.1"]["Friday Win / Milestone"] == "Fri 2026-11-27: Special outcome"
    assert rs["2.1"]["Notes"] == "Deliverable: A page"
    assert rs["P1"]["Status"] == "In Progress" and rs["P1"]["Notes"] == "1 of 2 tasks done"
    assert all(r["Reviewer"] == "N/A" and r["Review Result"] == "" for r in rs.values())
    errors, _ = check_rows(COLUMNS, list(rs.values()), set(rs), TODAY)
    assert errors == []


def test_reviewer_and_review_result_are_kept() -> None:
    existing = {
        "1.1": {
            "Reviewer": "Priya",
            "Review Result": "Disapproved",
            "Notes": "old | Review: add Hindi examples",
        }
    }
    r = by_id(rows(existing))["1.1"]
    assert (r["Reviewer"], r["Review Result"]) == ("Priya", "Disapproved")
    assert r["Notes"] == "reports/x.md | Review: add Hindi examples"


def test_passed_planned_due_date_is_not_kept_for_unstarted_tasks() -> None:
    p = plan()
    p[2].due = date(2026, 11, 20)
    p[2].start = date(2026, 11, 18)
    r = by_id(build_rows(p, TEXT, TODAY, {}))["1.2"]
    assert r["Due Date"] == ""
    errors, warnings = check_rows(COLUMNS, [r], None, TODAY)
    assert errors == [] and any("planned start" in w for w in warnings)


def test_missing_plain_name_is_refused() -> None:
    p = plan() + [plan_row("2.2", 2, 1, "Not started", start=date(2026, 12, 1))]
    with pytest.raises(SystemExit, match="2.2"):
        build_rows(p, TEXT, TODAY, {})


@pytest.mark.parametrize(
    ("column", "value", "message"),
    [
        ("Project Name", "Meeting summary", "Project Name"),
        ("Priority", "High", "Priority"),
        ("Status", "Completed", "Status"),
        ("Status", "Pending", "Status"),
        ("Start Date", "", "Start Date is required"),
        ("Start Date", "25/11/2026", "YYYY-MM-DD"),
        ("Due Date", "", "Due Date is required"),
        ("Dependency / Blocker", "Blocked", "must name a person"),
        ("Dependency / Blocker", "Pending", "must name a person"),
        ("Dependency / Blocker", "waiting on legal", "Name — explanation"),
        ("Friday Win / Milestone", "", "Friday Win / Milestone is empty"),
        ("Friday Win / Milestone", "Fri 2026-11-26: x", "not a Friday"),
        ("Reviewer", "Team", "Reviewer"),
        ("Reviewer", "Manager", "Reviewer"),
        ("Reviewer", "Pending", "Reviewer"),
        ("Review Result", "In Review", "Review Result"),
        ("Review Result", "Approved", "named Reviewer"),
    ],
)
def test_check_catches_each_rule(column: str, value: str, message: str) -> None:
    r = dict(by_id(rows())["1.1"])
    r[column] = value
    errors, _ = check_rows(COLUMNS, [r], None, TODAY)
    assert any(message in e for e in errors), errors


def test_disapproved_needs_review_comments() -> None:
    r = dict(by_id(rows())["1.1"], Reviewer="Priya", **{"Review Result": "Disapproved"})
    errors, _ = check_rows(COLUMNS, [r], None, TODAY)
    assert any("Disapproved" in e for e in errors)
    r["Notes"] += " | Review: needs Hindi examples"
    assert check_rows(COLUMNS, [r], None, TODAY)[0] == []


def test_columns_and_plan_traceability() -> None:
    rs = rows()
    errors, _ = check_rows(list(reversed(COLUMNS)), rs, None, TODAY)
    assert errors and "columns" in errors[0]
    errors, _ = check_rows(COLUMNS, rs[:-1], {r["Task ID"] for r in rs}, TODAY)
    assert any("missing from the tracker" in e for e in errors)


def test_generate_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plan_path = tmp_path / "plan.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Plan"
    ws.append(
        [
            "ID",
            "Phase",
            "Level",
            "Phase / task",
            "Details",
            "Assumptions",
            "Owner",
            "Needs (others)",
            "Start",
            "Due",
            "Status",
            "Completed on",
            "Days left",
            "Depends on",
            "Checklist principles",
            "Blocker",
            "Notes",
        ]
    )
    ws.append(["1", 1, 0, "Phase 1", None, None, "Akanksha", None, "=MIN(I3:I3)", None, "=x"])
    ws.append(
        [
            "1.1",
            1,
            1,
            "    t",
            None,
            None,
            "Akanksha",
            None,
            datetime(2026, 11, 20),
            datetime(2026, 11, 20),
            "Done",
            datetime(2026, 11, 20),
        ]
    )
    wb.save(plan_path)
    tracker = tmp_path / "tracker.xlsx"
    t = openpyxl.Workbook()
    t.active.append(COLUMNS)
    t.active.append(
        [
            "1.1",
            "Meeting Summary",
            "x",
            "A",
            "P2",
            "Done",
            "2026-11-20",
            "2026-11-20",
            "None",
            "Fri 2026-11-20: x",
            "",
            "Rahul",
            "Approved",
        ]
    )
    t.save(tracker)
    text = tmp_path / "text.toml"
    text.write_text(
        '[phases]\n"1" = { name = "Phase 1: P", outcome = "O" }\n[tasks]\n"1.1" = { name = "T" }\n'
    )
    monkeypatch.setattr(tt, "PLAN", plan_path)
    monkeypatch.setattr(tt, "TRACKER", tracker)
    monkeypatch.setattr(tt, "TEXT", text)
    monkeypatch.setattr(tt, "ROOT", tmp_path)
    assert tt.main(["generate", "--today", "2026-11-25"]) == 0
    header, out = tt.read_tracker(tracker)
    assert header == COLUMNS
    assert [(r["Task ID"], r["Reviewer"], r["Review Result"]) for r in out] == [
        ("P1", "N/A", ""),
        ("1.1", "Rahul", "Approved"),
    ]
    assert tt.main(["check", "--today", "2026-11-25"]) == 0

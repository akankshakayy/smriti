"""Plan rows inserted under their phase keep every formula and link working."""

import json
from pathlib import Path

import openpyxl
import pytest

import plan_insert
from plan_insert import shift_refs


def test_references_below_the_insertion_move_down() -> None:
    assert shift_refs('=IF(OR(K191="Done",J191=""),"",J191-TODAY())', 191, 6) == (
        '=IF(OR(K197="Done",J197=""),"",J197-TODAY())'
    )
    assert shift_refs("=MIN(I125:I190)", 191, 6) == "=MIN(I125:I190)"
    assert shift_refs("=Plan!K264&Plan!J110", 191, 6, "Plan!") == "=Plan!K270&Plan!J110"
    assert shift_refs("=A300+Plan!B200", 191, 2, "Plan!") == "=A300+Plan!B202"


@pytest.fixture
def plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    wb = openpyxl.Workbook()
    ov = wb.active
    ov.title = "Overview"
    ws = wb.create_sheet("Plan")
    header = ["ID", "Phase", "Level", "Phase / task", "Details", "Assumptions", "Owner",
              "Needs (others)", "Start", "Due", "Status", "Completed on", "Days left"]  # fmt: skip
    ws.append(header)
    ws.append(["1", 1, 0, "Phase one", None, None, None, None, "=MIN(I3:I4)", "=MAX(J3:J4)",
               '=IF(COUNTIF(K3:K4,"Done")=2,"Done","In progress")'])  # fmt: skip
    ws.append(["1.1", 1, 1, "a", None, None, None, None, None, None, "Done"])
    ws.append(["1.2", 1, 1, "b", None, None, None, None, None, None, "Done"])
    ws.append(["2", 2, 0, "Phase two", None, None, None, None, "=MIN(I6:I6)"])
    ws.append(["2.1", 2, 1, "c"])
    ov["A1"] = "=Plan!K5"
    ov["A2"] = "=Plan!K2"
    path = tmp_path / "plan.xlsx"
    wb.save(path)
    monkeypatch.setattr(plan_insert, "PLAN", path)
    return path


def test_inserting_under_a_phase_extends_it_and_moves_the_rest(plan: Path, tmp_path: Path) -> None:
    spec = tmp_path / "rows.json"
    row = {"ID": "1.3", "Phase / task": "new", "Status": "Not started", "Start": "2026-12-18"}
    spec.write_text(json.dumps({"after": "1.2", "rows": [row]}))
    assert plan_insert.main(str(spec)) == 0
    wb = openpyxl.load_workbook(plan)
    ws = wb["Plan"]
    assert [ws.cell(r, 1).value for r in range(2, 8)] == ["1", "1.1", "1.2", "1.3", "2", "2.1"]
    assert ws["I2"].value == "=MIN(I3:I5)"
    assert ws["K2"].value == '=IF(COUNTIF(K3:K5,"Done")=3,"Done","In progress")'
    assert ws["I6"].value == "=MIN(I7:I7)"
    assert ws["M5"].value == '=IF(OR(K5="Done",J5=""),"",J5-TODAY())'
    assert wb["Overview"]["A1"].value == "=Plan!K6"  # phase two's row moved
    assert wb["Overview"]["A2"].value == "=Plan!K2"
